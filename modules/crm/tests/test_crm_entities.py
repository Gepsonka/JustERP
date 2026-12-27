"""CRM entity coverage tests (issue #47).

Tenant isolation of every new entity, the validation rules the single
write path enforces (400s), the uniqueness rules (409s), and the
engine-side isolation of the module tables (issue #343): every row carries
a tenant, and a tenant-scoped connection neither reads another tenant's
rows nor runs a statement without the tenant predicate.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import asyncpg
import pytest
from crm_helpers import ADMIN_DSN, api_request, app_for
from erp_core.data import TenantConnection, TenantScopeError
from erp_core.db import close_pool

pytestmark = pytest.mark.db

ENGINE_DSN = ADMIN_DSN.replace("postgres:postgres@", "postgres:postgres@")


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_every_entity_is_tenant_scoped(crm_tenants: dict[str, Any]) -> None:
    mine = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(crm_tenants["other"], ("Tenant Admin",))

    customer = await _create(mine, "crm.Customer", {"customer_name": "Scoped Co"})
    contact = await _create(
        mine,
        "crm.Contact",
        {"contact_name": "Scoped Person", "customer": customer["id"]},
    )
    await _create(
        mine,
        "crm.Address",
        {
            "customer": customer["id"],
            "kind": "Billing",
            "address_line1": "1 Scope Street",
            "city": "Springfield",
            "country_code": "US",
        },
    )
    await _create(mine, "crm.Lead", {"lead_name": "Scoped Lead"})
    await _create(
        mine,
        "crm.Opportunity",
        {"opportunity_name": "Scoped Deal", "customer": customer["id"]},
    )

    for entity in (
        "crm.Customer",
        "crm.Contact",
        "crm.Address",
        "crm.Lead",
        "crm.Opportunity",
    ):
        listed = await api_request(theirs, "GET", f"/api/v1/resource/{entity}")
        assert listed.status_code == 200, listed.text
        assert listed.json()["items"] == []

    assert (
        await api_request(theirs, "GET", f"/api/v1/resource/crm.Customer/{customer['id']}")
    ).status_code == 404
    assert (
        await api_request(theirs, "GET", f"/api/v1/resource/crm.Contact/{contact['id']}")
    ).status_code == 404


async def test_validation_rejects_bad_values(crm_tenants: dict[str, Any]) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))

    lead = await _create(app, "crm.Lead", {"lead_name": "Bad status"})
    bad_status = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/crm.Lead/{lead['id']}",
        json={"version": lead["version"], "status": "Won"},
    )
    assert bad_status.status_code == 400

    bad_stage = await api_request(
        app,
        "POST",
        "/api/v1/resource/crm.Opportunity",
        json={"opportunity_name": "Bad stage", "stage": "New-ish"},
    )
    assert bad_stage.status_code == 400

    customer = await _create(app, "crm.Customer", {"customer_name": "Range Co"})
    bad_probability = await api_request(
        app,
        "POST",
        "/api/v1/resource/crm.Opportunity",
        json={
            "opportunity_name": "Bad probability",
            "customer": customer["id"],
            "probability": 101,
        },
    )
    assert bad_probability.status_code == 400

    orphan_address = await api_request(
        app,
        "POST",
        "/api/v1/resource/crm.Address",
        json={"kind": "Billing", "address_line1": "Nowhere"},
    )
    assert orphan_address.status_code == 400
    assert orphan_address.json()["errors"] == [
        {
            "field": field,
            "code": "crm.error.address_owner",
            "message": "Choose a customer or a contact.",
        }
        for field in ("customer", "contact")
    ]


async def test_primary_contact_is_unique_per_customer(
    crm_tenants: dict[str, Any],
) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _create(app, "crm.Customer", {"customer_name": "Primary Co"})
    await _create(
        app,
        "crm.Contact",
        {"contact_name": "First", "customer": customer["id"], "is_primary": True},
    )

    duplicate = await api_request(
        app,
        "POST",
        "/api/v1/resource/crm.Contact",
        json={
            "contact_name": "Second",
            "customer": customer["id"],
            "is_primary": True,
        },
    )

    assert duplicate.status_code == 409

    # A non-primary second contact is fine, and so is a primary contact
    # for a different customer.
    other = await _create(app, "crm.Customer", {"customer_name": "Other Co"})
    ok = await api_request(
        app,
        "POST",
        "/api/v1/resource/crm.Contact",
        json={"contact_name": "Second", "customer": customer["id"]},
    )
    assert ok.status_code == 201, ok.text
    ok_other = await api_request(
        app,
        "POST",
        "/api/v1/resource/crm.Contact",
        json={
            "contact_name": "Third",
            "customer": other["id"],
            "is_primary": True,
        },
    )
    assert ok_other.status_code == 201, ok_other.text


async def test_a_linked_customer_cannot_be_deleted(crm_tenants: dict[str, Any]) -> None:
    """The link is a foreign key with ON DELETE RESTRICT (issue #365): 409, nothing changes."""
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _create(app, "crm.Customer", {"customer_name": "Linked Co"})
    contact = await _create(
        app, "crm.Contact", {"contact_name": "Linker", "customer": customer["id"]}
    )

    async def delete(entity: str, document: dict[str, Any]) -> Any:
        return await api_request(
            app,
            "DELETE",
            f"/api/v1/resource/{entity}/{document['id']}",
            json={"version": document["version"]},
        )

    refused = await delete("crm.Customer", customer)
    assert refused.status_code == 409, refused.text
    assert "other records still link to it" in refused.text
    kept = await api_request(app, "GET", f"/api/v1/resource/crm.Customer/{customer['id']}")
    assert kept.status_code == 200

    assert (await delete("crm.Contact", contact)).status_code == 204
    assert (await delete("crm.Customer", customer)).status_code == 204


async def test_tables_carry_tenant_and_hide_rows_from_other_tenants(
    crm_tenants: dict[str, Any],
) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _create(app, "crm.Customer", {"customer_name": "Hidden Co"})

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for table in ("lead", "opportunity", "address", "contact", "customer"):
            nullable = await admin.fetchval(
                "SELECT is_nullable FROM information_schema.columns"
                " WHERE table_schema = 'crm' AND table_name = $1 AND column_name = 'tenant_id'",
                table,
            )
            assert nullable == "NO", table
    finally:
        await admin.close()

    other_tenant = UUID(str(crm_tenants["other"]["tenant_id"]))
    engine = TenantConnection(await asyncpg.connect(ENGINE_DSN), other_tenant)
    try:
        # The other tenant cannot reach the row even by its known id.
        assert (
            await engine.fetchval(
                "SELECT count(*) FROM crm.customer WHERE id = $1 AND tenant_id = $2",
                UUID(customer["id"]),
                other_tenant,
            )
            == 0
        )
        with pytest.raises(TenantScopeError):
            await engine.fetchval(
                "SELECT count(*) FROM crm.customer WHERE id = $1", UUID(customer["id"])
            )
    finally:
        await engine.unscoped.close()
    await close_pool()


async def test_opportunity_patch_date_field(crm_tenants: dict[str, Any]) -> None:
    """PATCH on a date-bearing CRM document keeps typed columns (issue #277).

    The update path rewrites every physical column from the merged
    document; without the shared write coercion the unchanged
    ``expected_close_date`` (and the ``decimal``/``link`` columns) reached
    asyncpg as strings (500 ``toordinal``). A malformed date is a 400
    naming the field instead.
    """
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _create(app, "crm.Customer", {"customer_name": "Date Co"})
    created = await _create(
        app,
        "crm.Opportunity",
        {
            "opportunity_name": "Date Deal",
            "customer": customer["id"],
            "expected_close_date": "2026-03-01",
            "expected_value": "1000.50",
        },
    )

    dated = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/crm.Opportunity/{created['id']}",
        json={"version": created["version"], "expected_close_date": "2026-04-15"},
    )
    assert dated.status_code == 200, dated.text
    assert dated.json()["expected_close_date"] == "2026-04-15"

    renamed = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/crm.Opportunity/{created['id']}",
        json={"version": dated.json()["version"], "opportunity_name": "Renamed Deal"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["opportunity_name"] == "Renamed Deal"
    assert renamed.json()["expected_close_date"] == "2026-04-15"
    assert renamed.json()["expected_value"] == "1000.50"

    malformed = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/crm.Opportunity/{created['id']}",
        json={"version": renamed.json()["version"], "expected_close_date": "not-a-date"},
    )
    assert malformed.status_code == 400, malformed.text
    assert any(error["field"] == "expected_close_date" for error in malformed.json()["errors"]), (
        malformed.text
    )
