"""Multi-currency invoices (issue #60, ARCHITECTURE.md §20).

The invoice's currency and the tenant's base currency differ: the
posting date's quote from ``masterdata.CurrencyRate`` fills the rate
when the document carries none, the party leg records the transaction
currency/amount/rate, and the base legs always balance. JPY (0 places)
and KWD (3 places) prove the currency's own scale, like the accounting
suite. A document override wins when the tenant negotiates its own rate.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    create_account,
    fetch_gl,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"


async def _submit(app: Any, invoice: dict[str, Any]) -> dict[str, Any]:
    response = await submit_doc(app, INVOICE, invoice)
    assert response.status_code == 200, response.text
    return response.json()


async def test_jpy_invoice_posts_whole_yen_at_the_masterdata_rate(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        INVOICE,
        posting_date="2026-02-10",
        currency_code="JPY",
        lines=[{"item": "Widget", "qty": "1000", "rate": "1", "tax_rate": "10"}],
    )
    # JPY has no decimal places: 1000 + 100 tax stays whole yen.
    assert invoice["subtotal"] == "1000"
    assert invoice["tax_total"] == "100"
    assert invoice["grand_total"] == "1100"
    assert invoice["exchange_rate"] == "0.006700"
    assert invoice["base_currency"] == "USD"

    submitted = await _submit(app, invoice)
    assert submitted["status"] == "Unpaid"
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        party_leg = next(entry for entry in entries if entry["party_type"] == "Customer")
        assert party_leg["transaction_currency"] == "JPY"
        assert Decimal(str(party_leg["transaction_amount"])) == Decimal(1100)
        assert Decimal(str(party_leg["exchange_rate"])) == Decimal("0.0067")
        assert Decimal(str(party_leg["debit"])) == Decimal("7.37")
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("7.37")
    finally:
        await admin.close()


async def test_kwd_invoice_keeps_three_transaction_places(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        INVOICE,
        posting_date="2026-02-10",
        currency_code="KWD",
        lines=[{"item": "Service", "qty": "1.234", "rate": "2.5"}],
    )
    assert invoice["subtotal"] == "3.085"
    assert invoice["grand_total"] == "3.085"
    assert invoice["exchange_rate"] == "2.480000"
    submitted = await _submit(app, invoice)
    assert submitted["status"] == "Unpaid"
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        party_leg = next(entry for entry in entries if entry["party_type"] == "Customer")
        assert party_leg["transaction_currency"] == "KWD"
        assert Decimal(str(party_leg["transaction_amount"])) == Decimal("3.085")
        assert Decimal(str(party_leg["exchange_rate"])) == Decimal("2.48")
        assert Decimal(str(party_leg["debit"])) == Decimal("7.65")
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("7.65")
    finally:
        await admin.close()


async def test_document_rate_override_wins(fx_tenant: dict[str, Any]) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        INVOICE,
        posting_date="2026-02-10",
        currency_code="JPY",
        exchange_rate="0.0070",
        lines=[{"item": "Widget", "qty": "1000", "rate": "1"}],
    )
    assert Decimal(str(invoice["exchange_rate"])) == Decimal("0.007")
    await _submit(app, invoice)
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        party_leg = next(entry for entry in entries if entry["party_type"] == "Customer")
        assert Decimal(str(party_leg["debit"])) == Decimal("7.00")
    finally:
        await admin.close()


async def test_unknown_currency_and_missing_rate_are_refused(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    from invoicing_helpers import api_request

    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{INVOICE}",
        json={
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "currency_code": "XXQ",
            "lines": [{"item": "Widget", "qty": "1", "rate": "10"}],
        },
    )
    assert response.status_code == 400, response.text
    assert "currency" in response.text.lower()

    # A pair with no quote on/before the posting date needs a document rate.
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{INVOICE}",
        json={
            "customer": "ACME",
            "posting_date": "2025-01-10",
            "currency_code": "KWD",
            "lines": [{"item": "Widget", "qty": "1", "rate": "10"}],
        },
    )
    assert response.status_code == 400, response.text
    assert "exchange rate" in response.text.lower()


async def test_rounding_residue_across_three_income_groups_balances(
    fx_tenant: dict[str, Any],
) -> None:
    """Three 0.01 base groups against one 0.02 party leg still balance exactly."""
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    accounts = []
    for index in range(3):
        accounts.append(
            await create_account(
                app,
                code=f"RX-{index}",
                name=f"Residue income {index}",
                root_type="Income",
            )
        )
    invoice = await seed_invoice(
        app,
        INVOICE,
        posting_date="2026-02-10",
        currency_code="JPY",
        lines=[
            {
                "item": f"Line {index}",
                "qty": "1",
                "rate": "1",
                "income_account": account["id"],
            }
            for index, account in enumerate(accounts)
        ],
    )
    assert invoice["grand_total"] == "3"
    response = await submit_doc(app, INVOICE, invoice)
    assert response.status_code == 200, response.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("0.02")
        income_legs = [entry for entry in entries if entry["credit"] > 0]
        assert len(income_legs) == 2
        for leg in income_legs:
            assert Decimal(str(leg["credit"])) == Decimal("0.01")
    finally:
        await admin.close()


async def test_account_currency_matches_the_invoice_currency(
    fx_tenant: dict[str, Any],
) -> None:
    """A party account keeps one currency; the fallback and the setting honor it."""
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    eur = await create_account(
        app,
        code="AR-EUR",
        name="Euro receivable",
        root_type="Asset",
        account_type="receivable",
        currency="EUR",
    )
    jpy = await create_account(
        app,
        code="AR-JPY",
        name="Yen receivable",
        root_type="Asset",
        account_type="receivable",
        currency="JPY",
    )
    admin = await connect_admin()
    try:
        await admin.execute(
            "DELETE FROM accounting.account WHERE tenant_id = $1 AND account_code = $2",
            tenants["tenant_id"],
            "INV-6000",
        )
    finally:
        await admin.close()

    # No USD (or unqualified) receivable: a USD invoice is refused clearly.
    usd = await seed_invoice(app, INVOICE, lines=[{"item": "Widget", "qty": "1", "rate": "10"}])
    refused = await submit_doc(app, INVOICE, usd)
    assert refused.status_code == 400, refused.text
    assert "receivable" in refused.text.lower()
    assert "USD" in refused.text

    # The JPY invoice picks the JPY fallback and posts against it.
    yen = await seed_invoice(
        app,
        INVOICE,
        posting_date="2026-02-10",
        currency_code="JPY",
        lines=[{"item": "Widget", "qty": "100", "rate": "1"}],
    )
    submitted = await submit_doc(app, INVOICE, yen)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, yen["id"])
        party_leg = next(entry for entry in entries if entry["party_type"] == "Customer")
        assert str(party_leg["account"]) == jpy["id"]
    finally:
        await admin.close()

    # A configured EUR receivable refuses a JPY invoice before posting.
    read = await api_request(app, "GET", "/api/v1/settings/invoicing.InvoiceSettings")
    patched = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/invoicing.InvoiceSettings",
        json={"version": read.json()["version"], "receivable_account": eur["id"]},
    )
    assert patched.status_code == 200, patched.text
    yen = await seed_invoice(
        app,
        INVOICE,
        posting_date="2026-02-10",
        currency_code="JPY",
        lines=[{"item": "Widget", "qty": "100", "rate": "1"}],
    )
    refused = await submit_doc(app, INVOICE, yen)
    assert refused.status_code == 400, refused.text
    assert "kept in EUR" in refused.text
