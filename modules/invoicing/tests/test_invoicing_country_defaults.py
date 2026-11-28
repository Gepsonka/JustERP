"""Country-pack document defaults on a new invoice (issue #64).

The Company country selects a pack; the pack fills omitted fields only.
An explicit currency survives, and without the pack nothing changes.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.modules.features import invalidate_feature_cache
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    create_doc,
    fetch_gl,
    patch_doc,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"


async def _seed_tax_hu(admin: Any, tenant_id: Any) -> None:
    from erp_tax_hu import module as tax_hu_module

    await tax_hu_module.on_install(
        SimpleNamespace(tenant_id=tenant_id, connection=admin)  # type: ignore[arg-type]
    )


def _values(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "customer": "Acme Kft",
        "posting_date": "2026-06-01",
        "exchange_rate": "1",
        "lines": [{"item": "Consulting", "qty": "1", "rate": "1000", "tax_rate": "0"}],
    }
    values.update(overrides)
    return values


async def test_company_country_fills_defaults_but_explicit_currency_wins(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00001', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        defaulted = await create_doc(app, INVOICE, _values())
        assert defaulted["currency_code"] == "HUF"
        assert defaulted["tax_country"] == "HU"
        explicit = await create_doc(app, INVOICE, _values(currency_code="EUR"))
        assert explicit["currency_code"] == "EUR"
        assert explicit["tax_country"] == "HU"
    finally:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_without_a_pack_the_metadata_default_stays(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await create_doc(app, INVOICE, _values())
    assert invoice["currency_code"] == "USD"


async def test_disabled_pack_does_not_fill_document_or_company_defaults(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        # Company country HU, but tax_hu is NOT enabled for this tenant.
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00002', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        invoice = await create_doc(app, INVOICE, _values())
        assert invoice["currency_code"] == "USD"
        assert invoice["base_currency"] == "USD"
        assert invoice["exchange_rate"] == "1"
        assert not invoice.get("tax_country")
        # A blank explicit value is "untouched", not a USD lock-in.
        blank = await create_doc(app, INVOICE, _values(currency_code=""))
        assert blank["currency_code"] == "USD"
        other = app_for(invoicing_tenants["other"], ("Tenant Admin",))
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00003', 'Other Kft', 'HU')",
            uuid.uuid4(),
            invoicing_tenants["other"]["tenant_id"],
        )
        theirs = await create_doc(other, INVOICE, _values())
        assert theirs["currency_code"] == "USD"
        assert not theirs.get("tax_country")
    finally:
        await admin.execute(
            "DELETE FROM core.company WHERE tenant_id = ANY($1::uuid[])",
            [tenant_id, invoicing_tenants["other"]["tenant_id"]],
        )
        await admin.close()


async def test_invoice_settings_base_currency_beats_the_pack_default(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00004', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO invoicing.invoice_settings (id, tenant_id, name, base_currency)"
            " VALUES ($1, $2, 'INVSETTINGS-USD', 'USD')",
            uuid.uuid4(),
            tenant_id,
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        values = _values()
        values.pop("exchange_rate")  # USD document on a USD ledger needs no quote
        invoice = await create_doc(app, INVOICE, values)
        assert invoice["currency_code"] == "USD"
        assert invoice["base_currency"] == "USD"
        assert invoice["tax_country"] == "HU"
        settings = await api_request(app, "GET", "/api/v1/settings/invoicing.InvoiceSettings")
        assert settings.json()["base_currency"] == "USD"
        edited = await patch_doc(app, INVOICE, invoice, {"customer": "Edited Kft"})
        assert edited.status_code == 200, edited.text
        assert edited.json()["base_currency"] == "USD"
        assert edited.json()["exchange_rate"] == "1"
    finally:
        await admin.execute(
            "DELETE FROM invoicing.invoice_settings WHERE tenant_id = $1", tenant_id
        )
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_enabled_pack_validates_the_party_tax_number(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00005', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        refused = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{INVOICE}",
            json=_values(party_country="HU", tax_country="HU", tax_number="12345674-1-42"),
        )
        assert refused.status_code == 400, refused.text
        body = refused.json()
        assert body["errors"][0]["field"] == "tax_number"
        assert body["errors"][0]["code"] == "invoicing.error.invalid_tax_id"
        accepted = await create_doc(
            app, INVOICE, _values(party_country="HU", tax_country="HU", tax_number="10773381-2-44")
        )
        assert accepted["tax_number"] == "10773381-2-44"
    finally:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_reading_invoice_settings_does_not_rebase_an_existing_draft(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00010', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await admin.execute(
            "DELETE FROM invoicing.invoice_settings WHERE tenant_id = $1", tenant_id
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        values = _values()
        values.pop("exchange_rate")
        first = await create_doc(app, INVOICE, values)
        second = await create_doc(app, INVOICE, values)
        assert first["currency_code"] == second["currency_code"] == "HUF"
        assert first["base_currency"] == second["base_currency"] == "HUF"
        assert first["exchange_rate"] == second["exchange_rate"] == "1"
        assert first["grand_total"] == second["grand_total"]

        settings = await api_request(app, "GET", "/api/v1/settings/invoicing.InvoiceSettings")
        assert settings.status_code == 200, settings.text
        assert settings.json()["base_currency"] == ""

        edited = await patch_doc(app, INVOICE, first, {"customer": "Edited Kft"})
        assert edited.status_code == 200, edited.text
        edited_doc = edited.json()
        assert edited_doc["customer"] == "Edited Kft"
        assert edited_doc["base_currency"] == "HUF"
        assert edited_doc["exchange_rate"] == "1"
        assert edited_doc["grand_total"] == first["grand_total"]

        submitted = await submit_doc(app, INVOICE, edited_doc)
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["base_currency"] == "HUF"
        entries = await fetch_gl(admin, tenant_id, INVOICE, first["id"])
        assert entries
        assert all(entry["transaction_currency"] is None for entry in entries)
        assert sum((entry["debit"] for entry in entries), Decimal(0)) == sum(
            (entry["credit"] for entry in entries), Decimal(0)
        )
    finally:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_explicit_base_change_reresolves_the_rate_never_keeps_one(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00011', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await admin.execute(
            "DELETE FROM invoicing.invoice_settings WHERE tenant_id = $1", tenant_id
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        values = _values()
        values.pop("exchange_rate")
        invoice = await create_doc(app, INVOICE, values)
        assert invoice["base_currency"] == "HUF"
        assert invoice["exchange_rate"] == "1"

        settings = await api_request(app, "GET", "/api/v1/settings/invoicing.InvoiceSettings")
        assert settings.status_code == 200, settings.text
        explicit = await api_request(
            app,
            "PATCH",
            "/api/v1/settings/invoicing.InvoiceSettings",
            json={"version": settings.json()["version"], "base_currency": "USD"},
        )
        assert explicit.status_code == 200, explicit.text

        # No Master data quote exists yet: a base change must refuse, not
        # keep the old rate 1 as if 1 HUF were 1 USD.
        refused = await patch_doc(app, INVOICE, invoice, {"customer": "Edited Kft"})
        assert refused.status_code == 400, refused.text
        assert refused.json()["errors"][0]["code"] == "invoicing.error.missing_exchange_rate"
        stored = await admin.fetchrow(
            "SELECT base_currency, exchange_rate FROM invoicing.sales_invoice WHERE id = $1",
            invoice["id"],
        )
        assert stored["base_currency"] == "HUF"
        assert stored["exchange_rate"] == Decimal(1)

        # With a quote, the same edit rebases coherently to USD.
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'masterdata', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        owner = invoicing_tenants["users"]["admin"]["user_id"]
        currency_ids: dict[str, Any] = {}
        for code, places in (("HUF", 2), ("USD", 2)):
            currency_ids[code] = await admin.fetchval(
                "INSERT INTO masterdata.currency"
                " (tenant_id, name, code, currency_name, decimal_places, owner_id)"
                " VALUES ($1, $2, $3, $4, $5, $6) RETURNING id",
                tenant_id,
                f"CURR-{code}",
                code,
                code,
                places,
                owner,
            )
        await admin.execute(
            "INSERT INTO masterdata.currency_rate"
            " (tenant_id, name, from_currency, to_currency, rate_date, rate, owner_id)"
            " VALUES ($1, 'FX-HUF-USD', $2, $3, '2026-06-01', 0.0027, $4)",
            tenant_id,
            currency_ids["HUF"],
            currency_ids["USD"],
            owner,
        )
        invalidate_feature_cache(str(tenant_id))
        clear_module_enabled_cache()

        rebased = await patch_doc(app, INVOICE, invoice, {"customer": "Edited Kft"})
        assert rebased.status_code == 200, rebased.text
        rebased_doc = rebased.json()
        assert rebased_doc["base_currency"] == "USD"
        assert Decimal(rebased_doc["exchange_rate"]) == Decimal("0.0027")
        assert rebased_doc["grand_total"] == invoice["grand_total"]
    finally:
        await admin.execute("DELETE FROM masterdata.currency_rate WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM masterdata.currency WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'masterdata'",
            tenant_id,
        )
        await admin.execute(
            "DELETE FROM invoicing.invoice_settings WHERE tenant_id = $1", tenant_id
        )
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_tax_provider_suggestion_survives_a_settings_read(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00006', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        line = {"item": "Consulting", "qty": "3", "rate": "100.50", "tax_rate": "0"}
        first = await create_doc(app, INVOICE, _values(lines=[line]))
        assert first["grand_total"] == "382.91"

        settings = await api_request(app, "GET", "/api/v1/settings/core.TaxSettings")
        assert settings.status_code == 200, settings.text
        assert settings.json()["provider"] == ""
        assert settings.json()["effective_provider"] == "hu"
        second = await create_doc(app, INVOICE, _values(lines=[line]))
        assert second["grand_total"] == first["grand_total"]

        explicit = await api_request(
            app,
            "PATCH",
            "/api/v1/settings/core.TaxSettings",
            json={"version": settings.json()["version"], "provider": "simple"},
        )
        assert explicit.status_code == 200, explicit.text
        assert explicit.json()["provider"] == "simple"
        simple_total = await create_doc(app, INVOICE, _values(lines=[line]))
        assert simple_total["grand_total"] == "301.50"

        hungarian = await api_request(
            app,
            "PATCH",
            "/api/v1/settings/core.TaxSettings",
            json={"version": explicit.json()["version"], "provider": "hu"},
        )
        assert hungarian.status_code == 200, hungarian.text
        hu_total = await create_doc(app, INVOICE, _values(lines=[line]))
        assert hu_total["grand_total"] == "382.91"

        cleared = await api_request(
            app,
            "PATCH",
            "/api/v1/settings/core.TaxSettings",
            json={"version": hungarian.json()["version"], "provider": ""},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["provider"] == ""
        assert cleared.json()["effective_provider"] == "hu"
        stored = await admin.fetchval(
            "SELECT provider FROM core.tax_settings WHERE tenant_id = $1", tenant_id
        )
        assert stored == ""
    finally:
        await admin.execute("DELETE FROM core.tax_settings WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_explicit_tax_and_party_country_are_never_overwritten(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00007', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        explicit = await create_doc(
            app, INVOICE, _values(currency_code="USD", tax_country="DE", party_country="AT")
        )
        assert explicit["tax_country"] == "DE"
        assert explicit["party_country"] == "AT"
        party_only = await create_doc(
            app, INVOICE, _values(currency_code="USD", party_country="DE")
        )
        assert party_only["party_country"] == "DE"
        assert party_only["tax_country"] == "HU"
    finally:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_foreign_party_numbers_are_not_validated_by_the_hu_pack(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00008', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        for number in ("DE123456789", "ATU12345678", "US-12-3456789"):
            created = await create_doc(
                app, INVOICE, _values(currency_code="USD", tax_number=number)
            )
            assert created["tax_number"] == number
        purchase = await create_doc(
            app,
            "invoicing.PurchaseInvoice",
            {
                "supplier": "Foreign Supplier",
                "posting_date": "2026-06-01",
                "exchange_rate": "1",
                "currency_code": "USD",
                "tax_number": "GB123456789",
                "lines": [{"item": "Service", "qty": "1", "rate": "100", "tax_rate": "0"}],
            },
        )
        assert purchase["tax_number"] == "GB123456789"
        skipped = await create_doc(
            app, INVOICE, _values(currency_code="USD", party_country="DE", tax_number="DE123")
        )
        assert skipped["party_country"] == "DE"
        # An explicit seller tax country must not make the validator treat
        # a foreign party number as domestic.
        foreign_with_tax_country = await create_doc(
            app,
            INVOICE,
            _values(currency_code="USD", tax_country="HU", tax_number="DE123456789"),
        )
        assert foreign_with_tax_country["tax_number"] == "DE123456789"
    finally:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()


async def test_hu_company_without_settings_uses_huf_as_base(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
            " VALUES ($1, $2, 'COMP-00009', 'Acme Kft', 'HU')",
            uuid.uuid4(),
            tenant_id,
        )
        await admin.execute(
            "DELETE FROM invoicing.invoice_settings WHERE tenant_id = $1", tenant_id
        )
        await _seed_tax_hu(admin, tenant_id)
        app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
        values = _values()
        values.pop("exchange_rate")
        invoice = await create_doc(app, INVOICE, values)
        assert invoice["currency_code"] == "HUF"
        assert invoice["base_currency"] == "HUF"
        assert invoice["exchange_rate"] == "1"
    finally:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()
