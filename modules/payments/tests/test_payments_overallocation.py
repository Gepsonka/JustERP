"""Payment over-allocation guards (issue #61).

Allocation is capped by the invoice outstanding amount and by the payment
amount, at the service (submit, under invoice row locks) and in the
database (allocation trigger). Foreign tenants, cancelled invoices, other
parties and other currencies are refused, and submitting one draft twice
is an optimistic-lock race.
"""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_payment,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
PAYMENT = "payments.PaymentEntry"


def _app(tenants: dict[str, Any]) -> Any:
    return app_for(tenants["users"]["admin"], ("Tenant Admin",))


async def test_allocation_above_payment_amount_is_refused_at_create(
    payments_tenants: dict[str, Any],
) -> None:
    accounts = payments_tenants["accounts"]
    app = _app(payments_tenants)
    invoice = await submitted_invoice(app, SALES, amount="100")
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(accounts["6700"]),
            "amount": "50",
            "currency_code": "USD",
            "allocations": [allocation(invoice, invoice_type="Sales Invoice", amount="60")],
        },
    )
    assert response.status_code == 400, response.text


async def test_allocation_above_invoice_outstanding_is_refused_at_create(
    payments_tenants: dict[str, Any],
) -> None:
    accounts = payments_tenants["accounts"]
    app = _app(payments_tenants)
    invoice = await submitted_invoice(app, SALES, amount="100")
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(accounts["6700"]),
            "amount": "150",
            "currency_code": "USD",
            "allocations": [allocation(invoice, invoice_type="Sales Invoice", amount="101")],
        },
    )
    assert response.status_code == 400, response.text


async def test_submit_rechecks_the_outstanding_under_lock(
    payments_tenants: dict[str, Any],
) -> None:
    """A draft that was valid yesterday is refused after another payment lands."""
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _app(tenants)
    invoice = await submitted_invoice(app, SALES, amount="100")
    first = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="60",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="60")],
    )
    second = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="60",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="60")],
    )
    accepted = await submit_doc(app, PAYMENT, first)
    assert accepted.status_code == 200, accepted.text
    refused = await submit_doc(app, PAYMENT, second)
    assert refused.status_code == 400, refused.text
    assert "outstanding" in refused.text.lower()
    admin = await connect_admin()
    try:
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
                tenants["tenant_id"],
                UUID(second["id"]),
            )
            == 0
        )
    finally:
        await admin.close()


async def test_cancelled_invoice_cannot_receive_a_payment(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _app(tenants)
    invoice = await submitted_invoice(app, SALES, amount="100")
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="100",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="100")],
    )
    cancelled = await cancel_doc(app, SALES, invoice)
    assert cancelled.status_code == 200, cancelled.text
    response = await submit_doc(app, PAYMENT, payment)
    assert response.status_code == 400, response.text
    assert "submitted" in response.text.lower()


async def test_foreign_tenant_invoice_is_refused(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    ours = _app(tenants)
    theirs = app_for(tenants["other"], ("Tenant Admin",))
    foreign = await submitted_invoice(theirs, SALES, amount="100")
    response = await api_request(
        ours,
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
            "amount": "100",
            "currency_code": "USD",
            "allocations": [allocation(foreign, invoice_type="Sales Invoice", amount="100")],
        },
    )
    assert response.status_code == 400, response.text


async def test_other_party_and_currency_are_refused(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _app(tenants)
    invoice = await submitted_invoice(app, SALES, amount="100", party="ACME")
    other_party = await create_payment(
        app,
        party="Other Co",
        payment_account=accounts["6700"],
        amount="100",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="100")],
    )
    refused = await submit_doc(app, PAYMENT, other_party)
    assert refused.status_code == 400, refused.text
    assert "party" in refused.text.lower()

    wrong_currency = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(accounts["6700"]),
            "amount": "100",
            "currency_code": "EUR",
            "exchange_rate": "1.1",
            "allocations": [allocation(invoice, invoice_type="Sales Invoice", amount="100")],
        },
    )
    assert wrong_currency.status_code == 400, wrong_currency.text


async def test_database_trigger_refuses_direct_over_allocation(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _app(tenants)
    invoice = await submitted_invoice(app, SALES, amount="100")
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="200",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="50")],
    )
    admin = await connect_admin()
    try:
        with pytest.raises(asyncpg.PostgresError) as caught:
            await admin.execute(
                "INSERT INTO payments.payment_allocation"
                " (id, tenant_id, name, parent_id, parent_field, idx, invoice_type,"
                "  invoice, invoice_name, allocated_amount, owner_id)"
                " VALUES ($1, $2, $3, $4, 'allocations', 1, 'Sales Invoice', $5, $6, 60, $7)",
                uuid.uuid4(),
                tenants["tenant_id"],
                f"PAL-DIRECT-{uuid.uuid4().hex[:8]}",
                UUID(payment["id"]),
                UUID(invoice["id"]),
                invoice["name"],
                tenants["users"]["admin"]["user_id"],
            )
        assert "outstanding" in str(caught.value).lower()
    finally:
        await admin.close()


async def test_concurrent_payments_against_one_invoice_do_not_both_win(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _app(tenants)
    invoice = await submitted_invoice(app, SALES, amount="100")
    first = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="100",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="100")],
    )
    second = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="100",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="100")],
    )
    responses = await asyncio.wait_for(
        asyncio.gather(
            submit_doc(app, PAYMENT, first),
            submit_doc(app, PAYMENT, second),
        ),
        timeout=30,
    )
    assert sorted(response.status_code for response in responses) == [200, 400], [
        response.text for response in responses
    ]
    admin = await connect_admin()
    try:
        outstanding = await admin.fetchval(
            "SELECT outstanding_amount FROM invoicing.sales_invoice WHERE id = $1",
            UUID(invoice["id"]),
        )
        assert Decimal(str(outstanding)) == Decimal("0.00")
        posted = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_entity = $2 AND is_reversal = false",
            tenants["tenant_id"],
            PAYMENT,
        )
        assert posted == 2
    finally:
        await admin.close()
