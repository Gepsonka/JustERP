"""Country-pack document defaults on a new invoice (issue #64).

The Company country selects a pack; the pack fills omitted fields only.
An explicit currency survives, and without the pack nothing changes.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from invoicing_helpers import app_for, connect_admin, create_doc

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"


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
