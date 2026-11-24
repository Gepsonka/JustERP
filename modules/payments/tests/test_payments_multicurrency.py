"""Multi-currency payment rounding (issue #61).

JPY carries zero decimals and KWD three. With Master data enabled the
invoice and the payment both round with the currency's own places, and
the voucher's party leg carries the original currency, amount and rate
while the base legs stay at two decimals. The invoice outstanding amount
is kept in the transaction currency.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    connect_admin,
    create_bank_account,
    create_payment,
    fetch_gl,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PAYMENT = "payments.PaymentEntry"


@pytest.mark.parametrize(
    ("currency", "rate", "amount", "base"),
    [
        ("JPY", "0.0067", "1000", "6.70"),
        ("KWD", "2.48", "1.234", "3.06"),
    ],
)
async def test_foreign_payment_rounds_with_its_currency(
    fx_tenant: dict[str, Any], currency: str, rate: str, amount: str, base: str
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        SALES,
        posting_date="2026-02-15",
        currency=currency,
        lines=[{"item": "Service", "qty": "1", "rate": amount, "tax_rate": "0"}],
        exchange_rate=rate,
    )
    invoice_submitted = await submit_doc(app, SALES, invoice)
    assert invoice_submitted.status_code == 200, invoice_submitted.text
    invoice_doc = invoice_submitted.json()
    assert Decimal(invoice_doc["grand_total"]) == Decimal(amount)
    bank = await create_bank_account(
        app, account=accounts["6700"], bank_name=f"{currency} bank", currency=currency
    )
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        bank_account=bank["id"],
        amount=amount,
        currency=currency,
        posting_date="2026-02-15",
        exchange_rate=rate,
        allocations=[allocation(invoice_doc, invoice_type="Sales Invoice", amount=amount)],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["base_currency"] == "USD"
    assert Decimal(submitted.json()["exchange_rate"]) == Decimal(rate)

    reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice_doc['id']}")).json()
    assert Decimal(reread["outstanding_amount"]) == Decimal(0)
    assert reread["status"] == "Paid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, payment["id"])
        party_leg = next(row for row in entries if row["party_type"] == "Customer")
        assert party_leg["transaction_currency"] == currency
        assert Decimal(str(party_leg["transaction_amount"])) == Decimal(amount)
        assert Decimal(str(party_leg["exchange_rate"])) == Decimal(rate)
        assert Decimal(str(party_leg["credit"])) == Decimal(base)
        debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
        credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
        assert debit == credit == Decimal(base)
    finally:
        await admin.close()


async def test_foreign_payment_without_rate_is_refused(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        SALES,
        posting_date="2026-02-15",
        currency="JPY",
        lines=[{"item": "Service", "qty": "1", "rate": "1000"}],
        exchange_rate="0.0067",
    )
    submitted_invoice = await submit_doc(app, SALES, invoice)
    assert submitted_invoice.status_code == 200, submitted_invoice.text
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="1000",
        currency="JPY",
        posting_date="2026-02-20",
        allocations=[
            allocation(submitted_invoice.json(), invoice_type="Sales Invoice", amount="1000")
        ],
    )
    # The fixture has a quote dated 2026-02-15, so 02-20 still resolves it.
    accepted = await submit_doc(app, PAYMENT, payment)
    assert accepted.status_code == 200, accepted.text

    later = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="1",
        currency="JPY",
        posting_date="2026-03-20",
    )
    admin = await connect_admin()
    try:
        await admin.execute(
            "DELETE FROM masterdata.currency_rate WHERE tenant_id = $1", tenants["tenant_id"]
        )
    finally:
        await admin.close()
    refused = await submit_doc(app, PAYMENT, later)
    assert refused.status_code == 400, refused.text
    assert "exchange rate" in refused.text.lower()
