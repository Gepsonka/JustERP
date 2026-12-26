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
    settings = await _set_settings(app, INVOICE_SETTINGS, {"base_currency": "HUF"})
    assert settings["base_currency"] == "HUF"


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
        assert len(entries) == 5  # party + one income group + three non-zero tax legs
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

        statement = await api_request(
            app,
            "GET",
            "/api/v1/accounting/statements/trial_balance?periods=2026-06-01:2026-06-30",
        )
        assert statement.status_code == 200, statement.text
        body = statement.json()
        assert body["total_period_debit"] == ["5500.00"]
        assert body["total_period_credit"] == ["5500.00"]
        vat_row = next(row for row in body["rows"] if row["account"] == str(accounts["6200"]))
        assert vat_row["period_credit"] == ["500.00"]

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
        code="AA-9000",
        name="HU output VAT",
        root_type="Liability",
        account_type="tax",
    )
    settings_output = await create_account(
        app,
        code="ZZ-9100",
        name="Settings output VAT",
        root_type="Liability",
        account_type="tax",
    )
    await _set_settings(app, INVOICE_SETTINGS, {"tax_payable_account": settings_output["id"]})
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
        assert all(entry["account"] != UUID(str(settings_output["id"])) for entry in entries)
    finally:
        await admin.close()

    input_account = await create_account(
        app,
        code="AA-8000",
        name="HU input VAT",
        root_type="Asset",
        account_type="tax",
    )
    settings_input = await create_account(
        app,
        code="ZZ-8100",
        name="Settings input VAT",
        root_type="Asset",
        account_type="tax",
    )
    await _set_settings(app, INVOICE_SETTINGS, {"tax_receivable_account": settings_input["id"]})
    await _set_settings(app, HU_SETTINGS, {"input_tax_account": input_account["id"]})
    purchase = await _hu_invoice(
        app,
        PURCHASE,
        lines=[{"item": "Reverse", "qty": "1", "rate": "1000", "tax_category": "reverse_charge"}],
    )
    submitted = await submit_doc(app, PURCHASE, purchase)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenant["tenant_id"], PURCHASE, purchase["id"])
        assert any(
            entry["account"] == UUID(str(input_account["id"]))
            and Decimal(str(entry["debit"])) == Decimal("270.00")
            for entry in entries
        )
        assert all(entry["account"] != UUID(str(settings_input["id"])) for entry in entries)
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
    assert reverse["rate"] == "27"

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
        assert document["grand_total"] == "1270.00"
        rows = await _tax_rows(admin, tenant["tenant_id"], "sales_invoice_tax", invoice["id"])
        assert len(rows) == 1
        assert str(rows[0]["tax_code"]) == "HU-27"
        assert str(rows[0]["rate"]) == "27"
        assert str(rows[0]["taxable_base"]) == "1000.00"
        assert str(rows[0]["tax_amount"]) == "270.00"
    finally:
        await admin.close()

    # Amending the cancelled document starts a fresh draft at the new rate.
    cancelled = await cancel_doc(app, SALES, submitted.json())
    assert cancelled.status_code == 200, cancelled.text
    amended = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}/{invoice['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code == 200, amended.text
    copy = amended.json()
    assert copy["id"] != invoice["id"]
    assert copy["tax_total"] == "300.00"
    assert copy["tax_breakdown"][0]["rate"] == "30"
    resubmitted = await submit_doc(app, SALES, copy)
    assert resubmitted.status_code == 200, resubmitted.text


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
    current = (await api_request(app, "GET", f"/api/v1/settings/{TAX_SETTINGS}")).json()
    invalid = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{TAX_SETTINGS}",
        json={"version": current["version"], "provider": "not-a-pack"},
    )
    assert invalid.status_code == 400, invalid.text
    assert any(error["field"] == "provider" for error in invalid.json()["errors"])

    # A legacy row written before the validation hook still refuses cleanly.
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE core.tax_settings SET provider = 'not-a-pack' WHERE tenant_id = $1",
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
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
    from erp_core.modules.features import invalidate_feature_cache
    from erp_core.testing import clear_module_enabled_cache

    invalidate_feature_cache(str(tenant["tenant_id"]))
    clear_module_enabled_cache()
    current = (await api_request(app, "GET", f"/api/v1/settings/{TAX_SETTINGS}")).json()
    save = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{TAX_SETTINGS}",
        json={"version": current["version"], "provider": "hu"},
    )
    assert save.status_code == 400, save.text
    assert any(error["field"] == "provider" for error in save.json()["errors"])
    assert "enable the country pack" in save.text

    response = await _hu_response(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == "provider" for error in response.json()["errors"])
    assert "Tax Settings" in response.text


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


async def test_missing_output_and_input_tax_accounts_are_refused(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    admin = await connect_admin()
    try:
        await admin.execute(
            "DELETE FROM accounting.account WHERE tenant_id = $1 AND account_type = 'tax'",
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
    sale = await _hu_invoice(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    refused = await submit_doc(app, SALES, sale)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "tax_account" for error in refused.json()["errors"])

    purchase = await _hu_invoice(
        app,
        PURCHASE,
        lines=[{"item": "Reverse", "qty": "1", "rate": "1000", "tax_category": "reverse_charge"}],
    )
    refused = await submit_doc(app, PURCHASE, purchase)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "tax_account" for error in refused.json()["errors"])


async def test_sale_reverse_charge_posts_no_tax(hu_tenant: dict[str, Any]) -> None:
    tenant = hu_tenant
    accounts = tenant["accounts"]
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    invoice = await _hu_invoice(
        app,
        SALES,
        lines=[{"item": "Reverse", "qty": "1", "rate": "1000", "tax_category": "reverse_charge"}],
    )
    assert invoice["tax_total"] == "0.00"
    assert invoice["grand_total"] == "1000.00"
    row = invoice["tax_breakdown"][0]
    assert row["reverse_charge"] is True
    assert row["tax_amount"] == "270.00"
    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenant["tenant_id"], SALES, invoice["id"])
        assert all(entry["account"] != accounts["6200"] for entry in entries)
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("1000.00")
    finally:
        await admin.close()
    cancelled = await cancel_doc(app, SALES, submitted.json())
    assert cancelled.status_code == 200, cancelled.text


async def test_invoice_context_fields_drive_the_provider_defaults(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    intra_eu = await _hu_invoice(
        app,
        SALES,
        party_country="GR",
        tax_number="EL123456789",
        lines=[{"item": "EU", "qty": "1", "rate": "1000"}],
    )
    assert intra_eu["tax_breakdown"][0]["tax_category"] == "intra_eu"
    assert intra_eu["tax_total"] == "0.00"

    export = await _hu_invoice(
        app,
        SALES,
        party_country="US",
        lines=[{"item": "Export", "qty": "1", "rate": "1000"}],
    )
    assert export["tax_breakdown"][0]["tax_category"] == "export"

    exempt = await _hu_invoice(
        app,
        SALES,
        tax_status="Exempt",
        lines=[{"item": "Exempt", "qty": "1", "rate": "1000"}],
    )
    assert exempt["tax_breakdown"][0]["tax_category"] == "exempt"

    foreign_seller = await _hu_invoice(
        app,
        SALES,
        tax_country="US",
        party_country="DE",
        tax_number="DE123456789",
        lines=[{"item": "US seller", "qty": "1", "rate": "1000"}],
    )
    assert foreign_seller["tax_breakdown"][0]["tax_category"] == "standard"
    assert foreign_seller["tax_total"] == "270.00"


async def test_draft_edit_replaces_the_breakdown_rows(hu_tenant: dict[str, Any]) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    invoice = await _hu_invoice(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    assert invoice["tax_total"] == "270.00"
    line = {key: value for key, value in invoice["lines"][0].items() if value is not None}
    for computed in ("discount_amount", "amount", "tax_amount"):
        line.pop(computed, None)
    line["tax_category"] = "reduced5"
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{SALES}/{invoice['id']}",
        json={"version": invoice["version"], "lines": [line]},
    )
    assert patched.status_code == 200, patched.text
    document = patched.json()
    assert document["tax_total"] == "50.00"
    assert [row["tax_code"] for row in document["tax_breakdown"]] == ["HU-5"]

    # A real zero override still wins when the policy allows it.
    line["tax_category"] = "standard"
    line["tax_rate"] = "0"
    zero = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{SALES}/{document['id']}",
        json={"version": document["version"], "lines": [line]},
    )
    assert zero.status_code == 200, zero.text
    assert zero.json()["tax_total"] == "0.00"


async def test_hu_foreign_currency_tax_and_rounding_drift(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    accounts = tenant["accounts"]
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    invoice = await _hu_invoice(
        app,
        SALES,
        currency_code="EUR",
        exchange_rate="1.2345",
        lines=[
            {"item": "A", "qty": "1", "rate": "0.07", "tax_category": "standard"},
            {"item": "B", "qty": "1", "rate": "1.11", "tax_category": "reduced18"},
            {"item": "C", "qty": "7", "rate": "0.07", "tax_category": "reduced5"},
            {"item": "D", "qty": "1", "rate": "100", "tax_category": "standard"},
        ],
    )
    assert invoice["tax_total"] == "27.24"
    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenant["tenant_id"], SALES, invoice["id"])
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit
        tax_credits = sum(
            (
                Decimal(str(entry["credit"]))
                for entry in entries
                if entry["account"] == accounts["6200"]
            ),
            Decimal(0),
        )
        from erp_invoicing.posting import _cents

        expected = Decimal(_cents(Decimal("27.24"), rate=Decimal("1.2345"))) / 100
        assert tax_credits == expected
    finally:
        await admin.close()


async def test_huge_tax_invoice_is_a_400_not_a_500(hu_tenant: dict[str, Any]) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}",
        json={
            "customer": "ACME",
            "posting_date": "2026-06-01",
            "currency_code": "HUF",
            "lines": [
                {
                    "item": "Huge",
                    "qty": "9999999999999999",
                    "rate": "1",
                    "tax_category": "standard",
                }
            ],
        },
    )
    assert response.status_code == 400, response.text
    assert any(
        error["field"] in {"grand_total", "tax_total"} for error in response.json()["errors"]
    )


async def test_concurrent_tax_submit_and_cancel_after_cancel(
    hu_tenant: dict[str, Any],
) -> None:
    import asyncio

    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    invoice = await _hu_invoice(
        app,
        SALES,
        lines=[{"item": "Standard", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    first, second = await asyncio.gather(
        submit_doc(app, SALES, invoice), submit_doc(app, SALES, invoice)
    )
    assert min([first.status_code, second.status_code]) == 200
    assert sorted([first.status_code, second.status_code])[1] in {400, 409}
    winner = first if first.status_code == 200 else second
    cancelled = await cancel_doc(app, SALES, winner.json())
    assert cancelled.status_code == 200, cancelled.text
    again = await cancel_doc(app, SALES, cancelled.json())
    assert again.status_code == 400, again.text


async def test_masterdata_rounding_rule_reaches_the_tax_engine(
    hu_fx_tenant: dict[str, Any],
) -> None:
    tenant = hu_fx_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    read = await api_request(app, "GET", f"/api/v1/settings/{TAX_SETTINGS}")
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{TAX_SETTINGS}",
        json={"version": read.json()["version"], "provider": "hu"},
    )
    assert patched.status_code == 200, patched.text
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE masterdata.currency SET rounding = 'down'"
            " WHERE tenant_id = $1 AND code = 'JPY'",
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
    invoice = await _hu_invoice(
        app,
        SALES,
        posting_date="2026-02-10",
        currency_code="JPY",
        lines=[
            {"item": "Rounding", "qty": "1", "rate": "7", "tax_category": "standard"},
        ],
    )
    # 7 * 27% = 1.89; down to whole yen gives 1, half-up would give 2.
    assert invoice["tax_total"] == "1"


async def test_hu_jpy_and_kwd_tax_keep_their_currency_places(
    hu_fx_tenant: dict[str, Any],
) -> None:
    tenant = hu_fx_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    read = await api_request(app, "GET", f"/api/v1/settings/{TAX_SETTINGS}")
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{TAX_SETTINGS}",
        json={"version": read.json()["version"], "provider": "hu"},
    )
    assert patched.status_code == 200, patched.text
    jpy = await _hu_invoice(
        app,
        SALES,
        posting_date="2026-02-10",
        currency_code="JPY",
        exchange_rate="0.0067",
        lines=[{"item": "Yen", "qty": "1", "rate": "1000", "tax_category": "standard"}],
    )
    assert jpy["subtotal"] == "1000"
    assert jpy["tax_total"] == "270"
    assert jpy["grand_total"] == "1270"
    submitted = await submit_doc(app, SALES, jpy)
    assert submitted.status_code == 200, submitted.text

    kwd = await _hu_invoice(
        app,
        SALES,
        posting_date="2026-02-10",
        currency_code="KWD",
        exchange_rate="2.48",
        lines=[{"item": "Dinar", "qty": "1", "rate": "1000.123", "tax_category": "standard"}],
    )
    assert kwd["subtotal"] == "1000.123"
    assert kwd["tax_total"] == "270.033"
    assert kwd["grand_total"] == "1270.156"
    submitted = await submit_doc(app, SALES, kwd)
    assert submitted.status_code == 200, submitted.text


async def test_reverse_charge_missing_counter_account_is_refused(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    admin = await connect_admin()
    try:
        await admin.execute(
            "DELETE FROM accounting.account WHERE tenant_id = $1 AND id = $2",
            tenant["tenant_id"],
            tenant["accounts"]["6200"],
        )
    finally:
        await admin.close()
    invoice = await _hu_invoice(
        app,
        PURCHASE,
        lines=[{"item": "Reverse", "qty": "1", "rate": "1000", "tax_category": "reverse_charge"}],
    )
    refused = await submit_doc(app, PURCHASE, invoice)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "tax_account" for error in refused.json()["errors"])


async def test_negative_line_amounts_are_refused_by_the_write_path(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}",
        json={
            "customer": "ACME",
            "posting_date": "2026-06-01",
            "lines": [
                {
                    "item": "Negative",
                    "qty": "1",
                    "rate": "-1",
                    "tax_category": "standard",
                }
            ],
        },
    )
    assert response.status_code == 400, response.text
    assert response.json()["errors"], response.text


async def _assert_foreign_tax_allocation(
    app: Any,
    admin: Any,
    tenant: dict[str, Any],
    entity: str,
    invoice: dict[str, Any],
    *,
    expected_legs: list[str],
    tax_account: str,
    side: str,
) -> None:
    from erp_invoicing.posting import _cents

    assert invoice["tax_total"] == "0.03"
    submit = await submit_doc(app, entity, invoice)
    assert submit.status_code == 200, submit.text
    entries = await fetch_gl(admin, tenant["tenant_id"], entity, invoice["id"])
    legs = [
        Decimal(str(entry[f"{side}"]))
        for entry in entries
        if entry["account"] == tenant["accounts"][tax_account]
    ]
    assert sorted(str(value) for value in legs) == sorted(expected_legs)
    tax_total = _cents(Decimal("0.03"), rate=Decimal("1.5"))
    assert sum(legs, Decimal(0)) == Decimal(tax_total) / 100
    debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
    credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
    assert debit == credit


async def test_foreign_tax_legs_are_allocated_not_rounded_per_row(
    hu_tenant: dict[str, Any],
) -> None:
    """Three 0.01 EUR taxes at 1.5: per-row rounding gives 0.06, total 0.05."""
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hungary(app)
    lines = [
        {"item": "Standard", "qty": "1", "rate": "0.04", "tax_category": "standard"},
        {"item": "Reduced 18", "qty": "1", "rate": "0.06", "tax_category": "reduced18"},
        {"item": "Reduced 5", "qty": "1", "rate": "0.20", "tax_category": "reduced5"},
    ]
    admin = await connect_admin()
    try:
        sale = await _hu_invoice(
            app,
            SALES,
            currency_code="EUR",
            exchange_rate="1.5",
            lines=lines,
        )
        assert [row["tax_amount"] for row in sale["tax_breakdown"]] == ["0.01", "0.01", "0.01"]
        await _assert_foreign_tax_allocation(
            app,
            admin,
            tenant,
            SALES,
            sale,
            expected_legs=["0.01", "0.02", "0.02"],
            tax_account="6200",
            side="credit",
        )

        purchase = await _hu_invoice(
            app,
            PURCHASE,
            currency_code="EUR",
            exchange_rate="1.5",
            lines=lines,
        )
        await _assert_foreign_tax_allocation(
            app,
            admin,
            tenant,
            PURCHASE,
            purchase,
            expected_legs=["0.01", "0.02", "0.02"],
            tax_account="6500",
            side="debit",
        )

        reverse = await _hu_invoice(
            app,
            PURCHASE,
            currency_code="EUR",
            exchange_rate="1.5",
            lines=[
                {
                    "item": "Reverse 27",
                    "qty": "1",
                    "rate": "0.04",
                    "tax_category": "reverse_charge",
                },
                {
                    "item": "Reverse 18",
                    "qty": "1",
                    "rate": "0.06",
                    "tax_category": "reverse_charge",
                    "tax_rate": "18",
                },
                {
                    "item": "Reverse 5",
                    "qty": "1",
                    "rate": "0.20",
                    "tax_category": "reverse_charge",
                    "tax_rate": "5",
                },
            ],
        )
        assert reverse["tax_total"] == "0.00"
        assert [row["tax_amount"] for row in reverse["tax_breakdown"]] == [
            "0.01",
            "0.01",
            "0.01",
        ]
        submit = await submit_doc(app, PURCHASE, reverse)
        assert submit.status_code == 200, submit.text
        entries = await fetch_gl(admin, tenant["tenant_id"], PURCHASE, reverse["id"])
        input_legs = [
            Decimal(str(entry["debit"]))
            for entry in entries
            if entry["account"] == tenant["accounts"]["6500"]
        ]
        output_legs = [
            Decimal(str(entry["credit"]))
            for entry in entries
            if entry["account"] == tenant["accounts"]["6200"]
        ]
        assert sorted(str(value) for value in input_legs) == ["0.01", "0.02", "0.02"]
        assert sorted(str(value) for value in output_legs) == ["0.01", "0.02", "0.02"]
        assert sum(input_legs, Decimal(0)) == Decimal("0.05")
        assert sum(output_legs, Decimal(0)) == Decimal("0.05")
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit
    finally:
        await admin.close()
