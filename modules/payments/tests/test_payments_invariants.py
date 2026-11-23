"""Outstanding-amount invariants (issue #61 acceptance criterion).

For every submitted invoice, ``grand total = outstanding + submitted
allocations``, and the receivable/payable account's postings reconcile
with the open amount: invoice debit minus payment credits equals the
invoice outstanding. Cancelling one payment restores exactly its share.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from payments_helpers import (
    allocation,
    app_for,
    cancel_doc,
    connect_admin,
    create_payment,
    fetch_gl,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
PAYMENT = "payments.PaymentEntry"


async def _outstanding_and_allocations(
    tenants: dict[str, Any], entity: str, invoice_id: str
) -> tuple[Decimal, Decimal, Decimal]:
    admin = await connect_admin()
    table = "sales_invoice" if entity == SALES else "purchase_invoice"
    try:
        row = await admin.fetchrow(
            f"SELECT grand_total, outstanding_amount FROM invoicing.{table} WHERE id = $1",
            UUID(invoice_id),
        )
        allocated = await admin.fetchval(
            "SELECT COALESCE(SUM(pa.allocated_amount), 0)"
            " FROM payments.payment_allocation pa"
            " JOIN payments.payment_entry pe"
            "   ON pe.id = pa.parent_id AND pe.tenant_id = pa.tenant_id"
            " WHERE pa.tenant_id = $1 AND pa.invoice = $2"
            " AND pe.docstatus = 1 AND pe.deleted_at IS NULL AND pa.deleted_at IS NULL",
            tenants["tenant_id"],
            UUID(invoice_id),
        )
        assert row is not None
        return (
            Decimal(str(row["grand_total"])),
            Decimal(str(row["outstanding_amount"])),
            Decimal(str(allocated)),
        )
    finally:
        await admin.close()


@pytest.mark.parametrize(
    ("entity", "party", "account", "receivable"),
    [
        (SALES, "ACME", "6000", True),
        (PURCHASE, "ACME", "6300", False),
    ],
)
async def test_outstanding_plus_allocations_always_equals_the_total(
    payments_tenants: dict[str, Any],
    entity: str,
    party: str,
    account: str,
    receivable: bool,
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, entity, amount="100", party=party)
    invoice_type = "Sales Invoice" if receivable else "Purchase Invoice"
    payment_type = "Receive" if receivable else "Pay"
    first = await create_payment(
        app,
        payment_type=payment_type,
        payment_account=tenants["accounts"]["6700"],
        amount="30",
        allocations=[allocation(invoice, invoice_type=invoice_type, amount="30")],
    )
    second = await create_payment(
        app,
        payment_type=payment_type,
        payment_account=tenants["accounts"]["6700"],
        amount="45",
        allocations=[allocation(invoice, invoice_type=invoice_type, amount="45")],
    )
    submitted_payments = []
    for draft in (first, second):
        submitted = await submit_doc(app, PAYMENT, draft)
        assert submitted.status_code == 200, submitted.text
        submitted_payments.append(submitted.json())

    total, outstanding, allocated = await _outstanding_and_allocations(
        tenants, entity, invoice["id"]
    )
    assert total == outstanding + allocated == Decimal("100")
    assert outstanding == Decimal("25")

    # The ledger party account reconciles with the open amount: invoice
    # debits minus payment credits (or the payable mirror) = outstanding.
    admin = await connect_admin()
    try:
        rows = await admin.fetch(
            "SELECT debit, credit FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND account = $2 AND is_reversal = false"
            " AND ((source_entity = $3 AND source_id = $4)"
            "   OR (source_entity = $5 AND source_id = ANY($6::uuid[])))",
            tenants["tenant_id"],
            tenants["accounts"][account],
            entity,
            UUID(invoice["id"]),
            PAYMENT,
            [UUID(str(draft["id"])) for draft in (first, second)],
        )
        debits = sum((Decimal(str(row["debit"])) for row in rows), Decimal(0))
        credits = sum((Decimal(str(row["credit"])) for row in rows), Decimal(0))
        net = debits - credits if receivable else credits - debits
        assert net == outstanding
    finally:
        await admin.close()

    # Cancelling one payment restores exactly its allocation.
    cancelled = await cancel_doc(app, PAYMENT, submitted_payments[0])
    assert cancelled.status_code == 200, cancelled.text
    total, outstanding, allocated = await _outstanding_and_allocations(
        tenants, entity, invoice["id"]
    )
    assert total == outstanding + allocated == Decimal("100")
    assert outstanding == Decimal("55")


async def test_payment_with_only_an_advance_keeps_invoice_untouched(
    payments_tenants: dict[str, Any],
) -> None:
    from payments_helpers import configure_advance

    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_advance(app, tenants["accounts"]["6800"])
    invoice = await submitted_invoice(app, SALES, amount="100")
    payment = await create_payment(app, payment_account=tenants["accounts"]["6700"], amount="40")
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    total, outstanding, allocated = await _outstanding_and_allocations(
        tenants, SALES, invoice["id"]
    )
    assert total == outstanding == Decimal("100")
    assert allocated == Decimal(0)
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
    finally:
        await admin.close()
    assert any(
        UUID(str(row["account"])) == tenants["accounts"]["6800"]
        and Decimal(str(row["credit"])) == Decimal("40")
        for row in entries
    )
