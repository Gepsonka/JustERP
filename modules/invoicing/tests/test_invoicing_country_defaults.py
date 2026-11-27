"""Country-pack document defaults on a new invoice (issue #64).

The Company country selects a pack; the pack fills omitted fields only.
An explicit currency survives, and without the pack nothing changes.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from invoicing_helpers import api_request, app_for, connect_admin, create_doc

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
            json=_values(tax_country="HU", tax_number="12345674-1-42"),
        )
        assert refused.status_code == 400, refused.text
        body = refused.json()
        assert body["errors"][0]["field"] == "tax_number"
        assert body["errors"][0]["code"] == "invoicing.error.invalid_tax_id"
        accepted = await create_doc(
            app, INVOICE, _values(tax_country="HU", tax_number="10773381-2-44")
        )
        assert accepted["tax_number"] == "10773381-2-44"
    finally:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
            tenant_id,
        )
        await admin.close()
