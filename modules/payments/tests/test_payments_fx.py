"""Realized FX gain/loss and allocation rounding (issue #61).

A foreign invoice is settled at its own base amount; the difference to
the payment's base amount posts to the configured exchange gain/loss
account, so the party control account returns to zero when the invoice is
fully paid. The same tests cover rate up/down, Receive/Pay, multi-invoice
cent distribution and the half-up base conversion boundary.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    configure_payment_settings,
    connect_admin,
    create_bank_account,
    create_payment,
    fetch_gl,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
PAYMENT = "payments.PaymentEntry"


async def _invoice(
    app: Any, entity: str, *, amount: str, rate: str, party: str = "ACME"
) -> dict[str, Any]:
    draft = await seed_invoice(
        app,
        entity,
        posting_date="2026-02-15",
        currency="KWD",
        party=party,
        lines=[{"item": "Service", "qty": "1", "rate": amount, "tax_rate": "0"}],
        exchange_rate=rate,
    )
    response = await submit_doc(app, entity, draft)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("entity", "payment_type", "party_account", "rate", "fx_side", "fx_amount"),
    [
        (SALES, "Receive", "6000", "2.60", "credit", "12.00"),
        (SALES, "Receive", "6000", "2.40", "debit", "8.00"),
        (PURCHASE, "Pay", "6300", "2.60", "debit", "12.00"),
        (PURCHASE, "Pay", "6300", "2.40", "credit", "8.00"),
    ],
)
async def test_realized_fx_difference_clears_the_party_account(
    fx_tenant: dict[str, Any],
    entity: str,
    payment_type: str,
    party_account: str,
    rate: str,
    fx_side: str,
    fx_amount: str,
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"], exchange=accounts["6800"])
    invoice = await _invoice(app, entity, amount="100", rate="2.48")
    invoice_type = "Sales Invoice" if entity == SALES else "Purchase Invoice"
    bank = await create_bank_account(
        app, account=accounts["6700"], bank_name="KWD bank", currency="KWD"
    )
    payment = await create_payment(
        app,
        payment_type=payment_type,
        payment_account=accounts["6700"],
        bank_account=bank["id"],
        amount="100",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate=rate,
        allocations=[allocation(invoice, invoice_type=invoice_type, amount="100")],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{entity}/{invoice['id']}")).json()
    assert Decimal(reread["outstanding_amount"]) == Decimal(0)
    assert reread["status"] == "Paid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        by_account: dict[UUID, list[dict[str, Any]]] = {}
        for entry in entries:
            by_account.setdefault(UUID(str(entry["account"])), []).append(entry)
        party_entries = by_account[accounts[party_account]]
        party_base = sum(
            (Decimal(str(row["debit"])) - Decimal(str(row["credit"])) for row in party_entries),
            Decimal(0),
        )
        # The invoice itself still holds the opposite party balance until we
        # add both sides below.
        invoice_entries = await fetch_gl(admin, tenants["tenant_id"], entity, UUID(invoice["id"]))
        invoice_party = sum(
            (
                Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
                for row in invoice_entries
                if UUID(str(row["account"])) == accounts[party_account]
            ),
            Decimal(0),
        )
        assert invoice_party + party_base == 0
        fx_entries = by_account[accounts["6800"]]
        assert sum((Decimal(str(row[fx_side])) for row in fx_entries), Decimal(0)) == Decimal(
            fx_amount
        )
        debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
        credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
        assert debit == credit
    finally:
        await admin.close()

    # Cancelling reverses the voucher, including the FX leg.
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        assert sum((Decimal(str(row["debit"])) for row in entries), Decimal(0)) == 0
        assert sum((Decimal(str(row["credit"])) for row in entries), Decimal(0)) == 0
    finally:
        await admin.close()


async def test_multi_invoice_allocation_distributes_odd_cents(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    first = await seed_invoice(app, SALES, amount="50.01")
    second = await seed_invoice(app, SALES, amount="50.02")
    for invoice in (first, second):
        submitted = await submit_doc(app, SALES, invoice)
        assert submitted.status_code == 200, submitted.text
        invoice.update(submitted.json())
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="100.03",
        allocations=[
            allocation(first, invoice_type="Sales Invoice", amount="50.01"),
            allocation(second, invoice_type="Sales Invoice", amount="50.02"),
        ],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        party_debits = sum(
            (
                Decimal(str(row["debit"]))
                for row in entries
                if UUID(str(row["account"])) == accounts["6000"]
            ),
            Decimal(0),
        )
        # The bank leg is a single debit; the party side is credits.
        assert party_debits == Decimal(0)
        party_credits = sum(
            (
                Decimal(str(row["credit"]))
                for row in entries
                if UUID(str(row["account"])) == accounts["6000"]
            ),
            Decimal(0),
        )
        assert party_credits == Decimal("100.03")
    finally:
        await admin.close()
    for invoice in (first, second):
        reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
        assert Decimal(reread["outstanding_amount"]) == Decimal(0)
        assert reread["status"] == "Paid"


async def test_half_up_base_conversion_boundary(fx_tenant: dict[str, Any]) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await _invoice(app, SALES, amount="0.005", rate="1")
    bank = await create_bank_account(
        app, account=accounts["6700"], bank_name="KWD bank", currency="KWD"
    )
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        bank_account=bank["id"],
        amount="0.005",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate="1",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="0.005")],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        bank = next(row for row in entries if UUID(str(row["account"])) == accounts["6700"])
        # 0.005 base rounds half-up to 0.01; ROUND_DOWN would post 0 and
        # leave an unbalanced/zero voucher.
        assert Decimal(str(bank["debit"])) == Decimal("0.01")
    finally:
        await admin.close()
