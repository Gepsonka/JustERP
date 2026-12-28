"""What an invoice keeps from the moment it is submitted (issue #527).

Our company, the bank account, the unit, the delivery date and the tax in base
currency are written by the submit. Nothing may change them afterwards, neither
at the source nor on the invoice.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import clear_module_enabled_cache
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    fetch_gl,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
COMPANY = "core.Company"
BANK_ACCOUNT = "payments.BankAccount"
DETAILS = {
    "address_line1": "Fő utca 1.",
    "address_line2": "2. emelet",
    "postal_code": "1011",
    "city": "Budapest",
    "tax_id": "12345676-2-41",
    "vat_id": "HU12345676",
    "registration_number": "01-09-123456",
    "email": "hello@alfa.example",
    "phone": "+36 1 234 5678",
    "website": "https://alfa.example",
}
LINES = [{"item": "Widget", "qty": "1", "rate": "100", "uom": "pcs"}]


def _copy(invoice: dict[str, Any]) -> dict[str, Any]:
    return {field: value for field, value in invoice.items() if field.startswith("company_")}


async def _company(app: Any) -> dict[str, Any]:
    return await create_doc(app, COMPANY, {"company_name": "Alfa Kft.", **DETAILS})


async def _submitted(app: Any, entity: str, invoice: dict[str, Any]) -> dict[str, Any]:
    response = await submit_doc(app, entity, invoice)
    assert response.status_code == 200, response.text
    return await _read(app, entity, invoice["id"])


async def _read(app: Any, entity: str, invoice_id: str) -> dict[str, Any]:
    response = await api_request(app, "GET", f"/api/v1/resource/{entity}/{invoice_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def _enable_payments(tenant_id: UUID) -> None:
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'payments', 'enabled')",
            tenant_id,
        )
    finally:
        await admin.close()
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


@pytest.mark.parametrize("entity", [SALES, PURCHASE])
async def test_the_submit_stores_our_company(
    invoicing_tenants: dict[str, Any], entity: str
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    company = await _company(app)
    draft = await seed_invoice(app, entity, lines=LINES)

    invoice = await _submitted(app, entity, draft)

    assert set(_copy(draft).values()) == {None}
    assert invoice["company_id"] == company["id"]
    assert invoice["company_name"] == "Alfa Kft."
    assert {name: invoice[f"company_{name}"] for name in DETAILS} == DETAILS
    assert invoice["lines"][0]["uom"] == "pcs"


async def test_nothing_changes_the_copy(invoicing_tenants: dict[str, Any]) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    company = await _company(app)
    invoice = await _submitted(app, SALES, await seed_invoice(app, SALES, lines=LINES))
    stored = _copy(invoice)

    moved = await patch_doc(app, COMPANY, company, {"city": "Szeged", "tax_id": None})
    written = await patch_doc(app, SALES, invoice, {"company_city": "Szeged"})
    party = await patch_doc(app, SALES, invoice, {"party_city": "Szeged"})
    other = await _submitted(app, SALES, await seed_invoice(app, SALES, lines=LINES))

    assert moved.status_code == 200, moved.text
    assert written.status_code >= 400
    assert party.status_code >= 400
    assert other["company_city"] == "Szeged"
    assert other["company_tax_id"] is None
    assert _copy(await _read(app, SALES, invoice["id"])) == stored


async def test_a_draft_cannot_state_the_copy(invoicing_tenants: dict[str, Any]) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))

    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}",
        json={
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "company_name": "Somebody else",
            "lines": LINES,
        },
    )

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "company_name"


async def test_an_amendment_keeps_the_customer_and_takes_the_company_fresh(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    company = await _company(app)
    draft = await seed_invoice(
        app, SALES, lines=LINES, party_city="Győr", tax_number="B-1", delivery_date="2026-02-09"
    )
    invoice = await _submitted(app, SALES, draft)
    cancelled = await cancel_doc(app, SALES, invoice)
    assert cancelled.status_code == 200, cancelled.text
    await patch_doc(app, COMPANY, company, {"city": "Szeged"})

    amended = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}/{invoice['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code == 200, amended.text
    again = await _submitted(app, SALES, amended.json())

    assert set(_copy(amended.json()).values()) == {None}
    assert (again["party_city"], again["tax_number"]) == ("Győr", "B-1")
    assert again["delivery_date"] == "2026-02-09"
    assert again["company_city"] == "Szeged"
    assert (await _read(app, SALES, invoice["id"]))["company_city"] == "Budapest"


async def test_without_a_company_the_invoice_has_the_name_of_the_workspace(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    admin = await connect_admin()
    try:
        name = await admin.fetchval(
            "SELECT name FROM core.tenant WHERE id = $1", invoicing_tenants["tenant_id"]
        )
        invoice = await _submitted(app, SALES, await seed_invoice(app, SALES, lines=LINES))
        await admin.execute(
            "UPDATE core.tenant SET name = 'Renamed' WHERE id = $1",
            invoicing_tenants["tenant_id"],
        )
    finally:
        await admin.close()

    stored = _copy(await _read(app, SALES, invoice["id"]))
    assert stored.pop("company_name") == name != "Renamed"
    assert set(stored.values()) == {None}


async def test_a_deleted_company_is_not_the_one_on_the_invoice(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    old = await create_doc(app, COMPANY, {"company_name": "Old Kft.", **DETAILS})
    new = await create_doc(app, COMPANY, {"company_name": "New Kft."})
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE core.company SET deleted_at = now() WHERE id = $1", UUID(old["id"])
        )
    finally:
        await admin.close()

    invoice = await _submitted(app, SALES, await seed_invoice(app, SALES, lines=LINES))

    assert (invoice["company_id"], invoice["company_name"]) == (new["id"], "New Kft.")
    assert invoice["company_tax_id"] is None


async def test_the_default_bank_account_of_the_currency_is_stored(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    await _enable_payments(invoicing_tenants["tenant_id"])
    account = {"account": str(invoicing_tenants["accounts"]["6500"]), "invoice_default": True}
    dollars = await create_doc(
        app,
        BANK_ACCOUNT,
        {"bank_name": "Dollar Bank", "currency_code": "USD", "iban": "US1", "bic": "B1", **account},
    )
    await create_doc(
        app, BANK_ACCOUNT, {"bank_name": "Euro Bank", "currency_code": "EUR", **account}
    )

    sale = await _submitted(app, SALES, await seed_invoice(app, SALES, lines=LINES))
    purchase = await _submitted(app, PURCHASE, await seed_invoice(app, PURCHASE, lines=LINES))
    switched_off = await patch_doc(app, BANK_ACCOUNT, dollars, {"active": False})
    without = await _submitted(app, SALES, await seed_invoice(app, SALES, lines=LINES))

    assert switched_off.status_code == 200, switched_off.text
    assert sale["company_bank_name"] == "Dollar Bank"
    assert (sale["company_bank_iban"], sale["company_bank_bic"]) == ("US1", "B1")
    assert "company_bank_name" not in purchase
    assert without["company_bank_name"] is None
    kept = await _read(app, SALES, sale["id"])
    assert kept["company_bank_name"] == "Dollar Bank"


@pytest.mark.parametrize("entity", [SALES, PURCHASE])
async def test_the_tax_in_base_currency_is_the_one_in_the_ledger(
    invoicing_tenants: dict[str, Any], entity: str
) -> None:
    """Three rates whose shares do not come out even at this exchange rate."""
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    lines = [
        {"item": f"Item {rate}", "qty": "1", "rate": "0.37", "tax_rate": rate}
        for rate in ("27", "18", "5", "0")
    ]
    draft = await seed_invoice(
        app, entity, currency_code="EUR", exchange_rate="1.2345", lines=lines
    )

    invoice = await _submitted(app, entity, draft)

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, invoicing_tenants["tenant_id"], entity, UUID(invoice["id"]))
    finally:
        await admin.close()
    code = "6200" if entity == SALES else "6500"
    account = invoicing_tenants["accounts"][code]
    posted = sum(
        (entry["debit"] + entry["credit"] for entry in entries if entry["account"] == account),
        Decimal(0),
    )
    rows = [Decimal(row["base_tax_amount"] or 0) for row in invoice["tax_breakdown"]]
    assert posted > 0
    assert Decimal(invoice["base_tax_total"]) == posted
    assert sum(rows, Decimal(0)) == posted
    assert draft["base_tax_total"] is None


async def test_reverse_charge_is_no_part_of_the_tax_in_base_currency(
    hu_tenant: dict[str, Any],
) -> None:
    """The supplier did not charge it: the total has the 27% of the other line only."""
    from test_invoicing_tax import _hu_invoice, _use_hungary

    app = app_for(hu_tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    draft = await _hu_invoice(
        app,
        PURCHASE,
        currency_code="EUR",
        exchange_rate="1.5",
        lines=[
            {"item": "Standard", "qty": "1", "rate": "100", "tax_category": "standard"},
            {"item": "Reverse", "qty": "1", "rate": "1000", "tax_category": "reverse_charge"},
        ],
    )

    invoice = await _submitted(app, PURCHASE, draft)

    assert Decimal(invoice["tax_total"]) == Decimal(27)
    assert Decimal(invoice["base_tax_total"]) == Decimal("40.50")
    reverse = next(row for row in invoice["tax_breakdown"] if row["reverse_charge"])
    assert Decimal(reverse["base_tax_amount"]) == Decimal(405)


async def test_an_invoice_in_base_currency_does_not_repeat_the_tax(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))

    draft = await seed_invoice(app, SALES, lines=LINES, tax_rate="27")
    invoice = await _submitted(app, SALES, draft)

    assert Decimal(invoice["tax_total"]) == Decimal(27)
    assert invoice["base_tax_total"] is None


async def test_the_delivery_date_comes_from_the_delivery(sales_tenant: dict[str, Any]) -> None:
    from test_invoicing_overbilling import _delivery, _sales_masters, _sales_order

    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    note = await _delivery(app, masters, await _sales_order(app, masters))

    made = await api_request(
        app, "POST", f"/api/v1/invoicing/delivery-notes/{note['id']}/make-invoice", json={}
    )

    invoice = await _read(app, SALES, made.json()["invoice"]["id"])
    assert invoice["delivery_date"] == note["posting_date"]
