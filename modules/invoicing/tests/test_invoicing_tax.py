"""Invoices compute tax through the country pack (issue #63).

End-to-end through the API and the real ledger: Hungarian VAT rows are
stored on the invoice, the voucher's tax legs equal those rows, reverse
charge posts both sides without entering the total, rate changes never
rewrite a submitted invoice, and an unknown/disabled/misconfigured
provider refuses the document before anything is stored or posted.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_account,
    create_doc,
    fetch_gl,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
INVOICE_SETTINGS = "invoicing.InvoiceSettings"
TAX_SETTINGS = "core.TaxSettings"
HU_SETTINGS = "tax_hu.TaxSettings"


async def _set_settings(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    read = await api_request(app, "GET", f"/api/v1/settings/{entity}")
    assert read.status_code == 200, read.text
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{entity}",
        json={"version": read.json()["version"], **values},
    )
    assert patched.status_code == 200, patched.text
    return patched.json()


async def _use_hungary(app: Any) -> None:
    await _set_settings(app, TAX_SETTINGS, {"provider": "hu"})
    await _set_settings(app, INVOICE_SETTINGS, {"base_currency": "HUF"})


def _hu_values(
    entity: str,
    *,
    posting_date: str = "2026-06-01",
    lines: list[dict[str, Any]],
    **overrides: Any,
) -> dict[str, Any]:
    party = "customer" if entity == SALES else "supplier"
    values: dict[str, Any] = {
        party: "ACME",
        "posting_date": posting_date,
        "currency_code": "HUF",
        "tax_country": "HU",
        "party_country": "HU",
        "lines": lines,
    }
    values.update(overrides)
    return values


async def _hu_response(
    app: Any, entity: str, *, lines: list[dict[str, Any]], **overrides: Any
) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}", json=_hu_values(entity, lines=lines, **overrides)
    )


async def _hu_invoice(
    app: Any,
    entity: str,
    *,
    posting_date: str = "2026-06-01",
    lines: list[dict[str, Any]],
    **overrides: Any,
) -> dict[str, Any]:
    return await create_doc(
        app, entity, _hu_values(entity, posting_date=posting_date, lines=lines, **overrides)
    )


async def _tax_rows(
    admin: Any, tenant_id: Any, table: str, invoice_id: str
) -> list[dict[str, Any]]:
    rows = await admin.fetch(
        f"SELECT tax_code, tax_category, rate, taxable_base, tax_amount,"
        f" tax_account, reverse_charge, exemption_reason"
        f" FROM invoicing.{table}"
        f" WHERE tenant_id = $1 AND parent_id = $2 ORDER BY idx",
        tenant_id,
        invoice_id,
    )
    return [dict(row) for row in rows]


async def test_sales_invoice_computes_hu_tax_and_posts_the_same_rows(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    accounts = tenant["accounts"]
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    invoice = await _hu_invoice(
        app,
        SALES,
        lines=[
            {"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"},
            {"item": "Reduced 18", "qty": "1", "rate": "1000", "tax_category": "reduced18"},
            {"item": "Reduced 5", "qty": "1", "rate": "1000", "tax_category": "reduced5"},
            {"item": "Zero", "qty": "1", "rate": "1000", "tax_category": "zero"},
            {"item": "Exempt", "qty": "1", "rate": "1000", "tax_category": "exempt"},
        ],
    )
    assert invoice["subtotal"] == "5000.00"
    assert invoice["tax_total"] == "500.00"
    assert invoice["grand_total"] == "5500.00"
    breakdown = invoice["tax_breakdown"]
    assert {row["tax_category"] for row in breakdown} == {
        "standard",
        "reduced18",
        "reduced5",
        "zero",
        "exempt",
    }
    by_category = {row["tax_category"]: row for row in breakdown}
    assert by_category["standard"]["tax_amount"] == "270.00"
    assert by_category["reduced18"]["tax_amount"] == "180.00"
    assert by_category["reduced5"]["tax_amount"] == "50.00"
    assert by_category["zero"]["tax_amount"] == "0.00"
    assert by_category["exempt"]["exemption_reason"] == "Tárgyi adómentes (AAM)"

    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        rows = await _tax_rows(admin, tenant["tenant_id"], "sales_invoice_tax", invoice["id"])
        assert sum((Decimal(str(row["tax_amount"])) for row in rows), Decimal(0)) == Decimal(
            "500.00"
        )
        entries = await fetch_gl(admin, tenant["tenant_id"], SALES, invoice["id"])
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("5500.00")
        tax_credits = sum(
            (
                Decimal(str(entry["credit"]))
                for entry in entries
                if entry["account"] == accounts["6200"]
            ),
            Decimal(0),
        )
        assert tax_credits == Decimal("500.00")
        assert all(
            row["tax_account"] == accounts["6200"]
            for row in rows
            if Decimal(str(row["tax_amount"])) > 0
        )

        cancelled = await cancel_doc(app, SALES, submitted.json())
        assert cancelled.status_code == 200, cancelled.text
        entries = await fetch_gl(admin, tenant["tenant_id"], SALES, invoice["id"])
        assert sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0)) == Decimal(0)
        assert sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0)) == Decimal(0)
    finally:
        await admin.close()


async def test_pack_account_mapping_wins_over_invoice_settings(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    output = await create_account(
        app,
        code="HU-9000",
        name="HU output VAT",
        root_type="Liability",
        account_type="tax",
    )
    await _set_settings(app, HU_SETTINGS, {"output_tax_account": output["id"]})
    invoice = await _hu_invoice(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenant["tenant_id"], SALES, invoice["id"])
        tax_leg = next(entry for entry in entries if entry["account"] == UUID(str(output["id"])))
        assert Decimal(str(tax_leg["credit"])) == Decimal("270.00")
    finally:
        await admin.close()


async def test_purchase_reverse_charge_posts_both_sides(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    accounts = tenant["accounts"]
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    invoice = await _hu_invoice(
        app,
        PURCHASE,
        lines=[
            {"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"},
            {"item": "Reverse", "qty": "1", "rate": "1000", "tax_category": "reverse_charge"},
        ],
    )
    assert invoice["subtotal"] == "2000.00"
    assert invoice["tax_total"] == "270.00"
    assert invoice["grand_total"] == "2270.00"
    reverse = next(row for row in invoice["tax_breakdown"] if row["reverse_charge"])
    assert reverse["tax_amount"] == "270.00"
    assert reverse["rate"] == "27.00"

    submitted = await submit_doc(app, PURCHASE, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenant["tenant_id"], PURCHASE, invoice["id"])
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("2540.00")
        input_tax = sum(
            (
                Decimal(str(entry["debit"]))
                for entry in entries
                if entry["account"] == accounts["6500"]
            ),
            Decimal(0),
        )
        output_tax = sum(
            (
                Decimal(str(entry["credit"]))
                for entry in entries
                if entry["account"] == accounts["6200"]
            ),
            Decimal(0),
        )
        assert input_tax == Decimal("540.00")
        assert output_tax == Decimal("270.00")
        rows = await _tax_rows(admin, tenant["tenant_id"], "purchase_invoice_tax", invoice["id"])
        assert sum((Decimal(str(row["tax_amount"])) for row in rows), Decimal(0)) == Decimal(
            "540.00"
        )
    finally:
        await admin.close()


async def test_submitted_invoice_keeps_its_tax_rows_when_rates_change(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    invoice = await _hu_invoice(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE tax_hu.tax_rate SET rate = 30 WHERE tenant_id = $1 AND code = 'HU-27'",
            tenant["tenant_id"],
        )
        read = await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
        assert read.status_code == 200, read.text
        document = read.json()
        assert document["tax_total"] == "270.00"
        assert document["tax_breakdown"][0]["tax_amount"] == "270.00"
        assert document["tax_breakdown"][0]["rate"] == "27.00"
    finally:
        await admin.close()


async def test_documents_across_a_rate_change_use_the_right_rate(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    admin = await connect_admin()
    try:
        category = await admin.fetchval(
            "SELECT id FROM tax_hu.tax_category WHERE tenant_id = $1 AND code = 'standard'",
            tenant["tenant_id"],
        )
        await admin.execute(
            "UPDATE tax_hu.tax_rate SET valid_to = '2026-12-31'"
            " WHERE tenant_id = $1 AND code = 'HU-27'",
            tenant["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO tax_hu.tax_rate"
            " (tenant_id, name, code, category, rate, valid_from, valid_to, active, is_system)"
            " VALUES ($1, 'HU-RATE-90001', 'HU-27', $2, 30, '2027-01-01', NULL, true, false)",
            tenant["tenant_id"],
            category,
        )
    finally:
        await admin.close()
    old = await _hu_invoice(
        app,
        SALES,
        posting_date="2026-06-01",
        lines=[{"item": "Old", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    new = await _hu_invoice(
        app,
        SALES,
        posting_date="2027-06-01",
        lines=[{"item": "New", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    assert old["tax_total"] == "270.00"
    assert new["tax_total"] == "300.00"


async def test_unknown_provider_and_category_refuse_before_storing(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _set_settings(app, INVOICE_SETTINGS, {"base_currency": "HUF"})
    await _set_settings(app, TAX_SETTINGS, {"provider": "not-a-pack"})
    response = await _hu_response(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == "provider" for error in response.json()["errors"]), response.text
    listed = await api_request(app, "GET", f"/api/v1/resource/{SALES}?limit=10")
    assert listed.json()["items"] == []

    await _set_settings(app, TAX_SETTINGS, {"provider": "hu"})
    response = await _hu_response(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "bogus"}],
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == "lines[0].tax_category" for error in response.json()["errors"])


async def test_disabled_pack_is_refused_even_when_installed(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    admin = await connect_admin()
    try:
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
    from erp_api.module_routers import clear_module_enabled_cache
    from erp_core.modules.features import invalidate_feature_cache

    invalidate_feature_cache(str(tenant["tenant_id"]))
    clear_module_enabled_cache()
    response = await _hu_response(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == "provider" for error in response.json()["errors"])


async def test_line_override_policy_and_blank_optional_fields(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    overridden = await _hu_invoice(
        app,
        SALES,
        lines=[
            {
                "item": "Override",
                "qty": "1",
                "rate": "1000",
                "tax_category": "standard",
                "tax_rate": "5",
            }
        ],
    )
    assert overridden["tax_total"] == "50.00"

    await _set_settings(app, HU_SETTINGS, {"allow_line_override": False})
    refused = await _hu_response(
        app,
        SALES,
        lines=[
            {
                "item": "Override",
                "qty": "1",
                "rate": "1000",
                "tax_category": "standard",
                "tax_rate": "5",
            }
        ],
    )
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "lines[0].tax_rate" for error in refused.json()["errors"])

    # Blank optional fields (omitted or empty text) never 400. The platform
    # write model intentionally rejects an explicit null for plain columns,
    # so the form omits cleared optionals instead of sending null.
    await _set_settings(app, TAX_SETTINGS, {"provider": "simple"})
    blank = await create_doc(
        app,
        SALES,
        {
            "customer": "ACME",
            "posting_date": "2026-06-01",
            "currency_code": "HUF",
            "tax_number": "",
            "lines": [
                {
                    "item": "Widget",
                    "qty": "1",
                    "rate": "100",
                    "tax_category": "",
                }
            ],
        },
    )
    assert blank["grand_total"] == "100.00"
    assert blank["tax_total"] == "0.00"
