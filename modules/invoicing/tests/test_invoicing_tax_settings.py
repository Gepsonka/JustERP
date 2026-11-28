"""Tax settings, provider catalog, hooks and permissions (issue #63)."""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import api_request, app_for, connect_admin

pytestmark = pytest.mark.db

TAX_SETTINGS = "core.TaxSettings"
HU_SETTINGS = "tax_hu.TaxSettings"
TAX_RATE = "tax_hu.TaxRate"
TAX_CATEGORY = "tax_hu.TaxCategory"


async def _settings(app: Any, entity: str) -> dict[str, Any]:
    response = await api_request(app, "GET", f"/api/v1/settings/{entity}")
    assert response.status_code == 200, response.text
    return response.json()


async def _patch_settings(app: Any, entity: str, **values: Any) -> Any:
    document = await _settings(app, entity)
    return await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{entity}",
        json={"version": document["version"], **values},
    )


async def test_provider_settings_are_validated_normalized_and_listed(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    visitor = app_for(tenant["users"]["visitor"], ("Visitor",))
    invalid = await _patch_settings(app, TAX_SETTINGS, provider="not-a-pack")
    assert invalid.status_code == 400, invalid.text
    assert any(error["field"] == "provider" for error in invalid.json()["errors"])

    normalized = await _patch_settings(app, TAX_SETTINGS, provider=" HU ")
    assert normalized.status_code == 200, normalized.text
    assert normalized.json()["provider"] == "hu"
    assert normalized.json()["effective_provider"] == "hu"

    fallback = await _patch_settings(app, TAX_SETTINGS, provider="")
    assert fallback.status_code == 200, fallback.text
    # The stored fact is "no explicit choice"; the effective provider is
    # a separate response field, never written back as the provider.
    assert fallback.json()["provider"] == ""
    assert fallback.json()["effective_provider"] == "simple"
    reread = await _settings(app, TAX_SETTINGS)
    assert reread["provider"] == ""
    assert reread["effective_provider"] == "simple"

    providers = await api_request(app, "GET", "/api/v1/tax/providers")
    assert providers.status_code == 200, providers.text
    assert (await api_request(visitor, "GET", "/api/v1/tax/providers")).status_code == 403
    listed = {item["code"]: item for item in providers.json()["providers"]}
    assert set(listed) >= {"simple", "hu"}
    assert listed["simple"]["available"] is True
    assert listed["hu"]["available"] is True
    assert "Hungary" in listed["hu"]["label"]


async def test_saving_another_field_does_not_write_the_suggestion(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    created = await api_request(
        app,
        "POST",
        f"/api/v1/meta/{TAX_SETTINGS}/custom-fields",
        json={"name": "note", "type": "data", "label": "Note"},
    )
    assert created.status_code == 201, created.text
    try:
        settings = await _settings(app, TAX_SETTINGS)
        assert settings["provider"] == ""
        effective = settings["effective_provider"]
        assert effective in {"hu", "simple"}
        patched = await api_request(
            app,
            "PATCH",
            f"/api/v1/settings/{TAX_SETTINGS}",
            json={"version": settings["version"], "note": "keep the suggestion"},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["provider"] == ""
        assert patched.json()["effective_provider"] == effective
        admin = await connect_admin()
        try:
            stored = await admin.fetchval(
                "SELECT provider FROM core.tax_settings WHERE tenant_id = $1",
                tenant["tenant_id"],
            )
            assert stored == ""
        finally:
            await admin.close()
    finally:
        deleted = await api_request(
            app, "DELETE", f"/api/v1/meta/{TAX_SETTINGS}/custom-fields/note"
        )
        assert deleted.status_code in (200, 204), deleted.text


async def test_tax_settings_and_rates_are_permission_scoped(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    admin = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    manager = app_for(tenant["users"]["manager"], ("Invoicing Manager",))
    visitor = app_for(tenant["users"]["visitor"], ("Visitor",))

    assert (
        await api_request(visitor, "GET", f"/api/v1/settings/{TAX_SETTINGS}")
    ).status_code == 403
    assert (
        await api_request(manager, "GET", f"/api/v1/settings/{TAX_SETTINGS}")
    ).status_code == 403
    assert (await api_request(admin, "GET", f"/api/v1/settings/{TAX_SETTINGS}")).status_code == 200

    assert (await api_request(visitor, "GET", f"/api/v1/settings/{HU_SETTINGS}")).status_code == 403
    manager_read = await api_request(manager, "GET", f"/api/v1/settings/{HU_SETTINGS}")
    assert manager_read.status_code == 200, manager_read.text
    manager_write = await api_request(
        manager,
        "PATCH",
        f"/api/v1/settings/{HU_SETTINGS}",
        json={"version": manager_read.json()["version"], "default_category": "reduced5"},
    )
    assert manager_write.status_code == 403, manager_write.text

    manager_list = await api_request(manager, "GET", f"/api/v1/resource/{TAX_RATE}?limit=5")
    assert manager_list.status_code == 200, manager_list.text
    visitor_list = await api_request(visitor, "GET", f"/api/v1/resource/{TAX_RATE}?limit=5")
    assert visitor_list.status_code == 403, visitor_list.text
    manager_create = await api_request(
        manager,
        "POST",
        f"/api/v1/resource/{TAX_RATE}",
        json={
            "code": "HU-MANAGER",
            "category": str(tenant["accounts"]["6200"]),
            "rate": "1",
            "valid_from": "2030-01-01",
        },
    )
    assert manager_create.status_code == 403, manager_create.text

    # A real id from the other tenant is not visible through the service/API.
    db = await connect_admin()
    try:
        other_category = await db.fetchval(
            "INSERT INTO tax_hu.tax_category (tenant_id, name, code, treatment)"
            " VALUES ($1, 'TAXCAT-OTHER', 'other-only', 'vat') RETURNING id",
            tenant["other"]["tenant_id"],
        )
        other_rate = await db.fetchval(
            "INSERT INTO tax_hu.tax_rate"
            " (tenant_id, name, code, category, rate, valid_from)"
            " VALUES ($1, 'TAXRATE-OTHER', 'HU-OTHER', $2, 9, '2026-01-01') RETURNING id",
            tenant["other"]["tenant_id"],
            other_category,
        )
        try:
            cross = await api_request(admin, "GET", f"/api/v1/resource/{TAX_RATE}/{other_rate}")
            assert cross.status_code == 404, cross.text
            crossed_category = await api_request(
                admin, "GET", f"/api/v1/resource/{TAX_CATEGORY}/{other_category}"
            )
            assert crossed_category.status_code == 404, crossed_category.text
        finally:
            await db.execute(
                "DELETE FROM tax_hu.tax_rate WHERE tenant_id = $1",
                tenant["other"]["tenant_id"],
            )
            await db.execute(
                "DELETE FROM tax_hu.tax_category WHERE tenant_id = $1",
                tenant["other"]["tenant_id"],
            )
    finally:
        await db.close()


async def test_tax_pack_hooks_reject_overlap_backwards_ranges_and_seed_edits(
    hu_tenant: dict[str, Any],
) -> None:
    tenant = hu_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    category = await api_request(
        app,
        "GET",
        f'/api/v1/resource/{TAX_CATEGORY}?filters={{"field":"code","op":"=","value":"standard"}}',
    )
    assert category.status_code == 200, category.text
    category_id = category.json()["items"][0]["id"]

    backwards = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{TAX_RATE}",
        json={
            "code": "HU-BACKWARDS",
            "category": category_id,
            "rate": "5",
            "valid_from": "2026-02-01",
            "valid_to": "2026-01-01",
        },
    )
    assert backwards.status_code == 400, backwards.text
    assert any(error["field"] == "valid_to" for error in backwards.json()["errors"])

    overlap = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{TAX_RATE}",
        json={
            "code": "HU-OVERLAP",
            "category": category_id,
            "rate": "5",
            "valid_from": "2026-01-01",
        },
    )
    assert overlap.status_code == 400, overlap.text
    assert any(error["field"] == "valid_from" for error in overlap.json()["errors"])

    seeded = await api_request(
        app,
        "GET",
        f'/api/v1/resource/{TAX_RATE}?filters={{"field":"code","op":"=","value":"HU-18"}}',
    )
    seeded_doc = seeded.json()["items"][0]
    rewrite = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{TAX_RATE}/{seeded_doc['id']}",
        json={"version": seeded_doc["version"], "rate": "19"},
    )
    assert rewrite.status_code == 400, rewrite.text
    assert any(error["field"] == "rate" for error in rewrite.json()["errors"])

    close = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{TAX_RATE}/{seeded_doc['id']}",
        json={"version": seeded_doc["version"], "valid_to": "2026-01-31"},
    )
    assert close.status_code == 200, close.text

    blank_category = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{TAX_CATEGORY}",
        json={"code": "", "treatment": "vat"},
    )
    assert blank_category.status_code == 400, blank_category.text
    assert any(error["field"] == "code" for error in blank_category.json()["errors"])

    blank_default = await _patch_settings(app, HU_SETTINGS, default_category=" ")
    assert blank_default.status_code == 400, blank_default.text
    assert any(error["field"] == "default_category" for error in blank_default.json()["errors"])


async def test_generic_resource_routes_validate_tax_settings_on_create_and_patch(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenant = invoicing_tenants
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    created = await api_request(
        app,
        "POST",
        "/api/v1/resource/core.TaxSettings",
        json={"provider": "not-a-pack"},
    )
    # The generic route deliberately redirects singleton entities to the
    # settings API; the create_document call site is proved separately below.
    assert created.status_code == 400, created.text
    assert "use /api/v1/settings/core.TaxSettings" in created.text

    settings = await api_request(app, "GET", "/api/v1/settings/core.TaxSettings")
    assert settings.status_code == 200, settings.text
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/core.TaxSettings/{settings.json()['id']}",
        json={"version": settings.json()["version"], "provider": "also-not-a-pack"},
    )
    assert patched.status_code == 400, patched.text
    assert any(error["field"] == "provider" for error in patched.json()["errors"])

    disabled = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/core.TaxSettings/{settings.json()['id']}",
        json={"version": settings.json()["version"], "provider": "hu"},
    )
    assert disabled.status_code == 400, disabled.text
    assert "enable the country pack" in disabled.text
    db = await connect_admin()
    try:
        await db.execute("DELETE FROM core.tax_settings WHERE tenant_id = $1", tenant["tenant_id"])
    finally:
        await db.close()


async def test_create_document_call_site_validates_tax_settings(
    invoicing_tenants: dict[str, Any],
) -> None:
    """The direct create path (used by settings seeding) runs kernel validation."""
    from erp_api.registries import build_engine_registries
    from erp_api.resource.compiled import EngineHandle
    from erp_api.resource.write import create_document
    from erp_core import errors
    from erp_core.db import EngineTransaction
    from erp_core.permissions import PermissionBundle, PermissionRow

    class AllowAll:
        async def for_entity(self, connection: Any, *, tenant_id: Any, entity_key: str) -> Any:
            del connection, tenant_id
            return PermissionBundle(
                entity_key=entity_key,
                permissions=(
                    PermissionRow(
                        entity_key=entity_key,
                        role="Tenant Admin",
                        permlevel=0,
                        rights=frozenset({"read", "write", "create"}),
                    ),
                ),
            )

        async def for_user_permissions(
            self, connection: Any, *, tenant_id: Any, user_id: Any
        ) -> Any:
            del connection, tenant_id, user_id
            return ()

    tenant = invoicing_tenants
    admin = await connect_admin()
    try:
        registries = await build_engine_registries()
        engine = EngineHandle(
            tx=EngineTransaction(admin, tenant_id=tenant["tenant_id"]),
            registries=registries,
            tenant_id=tenant["tenant_id"],
            user_id=tenant["users"]["admin"]["user_id"],
            roles=("Tenant Admin",),
            permissions=AllowAll(),  # type: ignore[arg-type]
        )
        with pytest.raises(errors.ValidationError) as caught:
            await create_document(engine, "core.TaxSettings", {"provider": "not-a-pack"})
        assert caught.value.field_errors[0]["field"] == "provider"
    finally:
        await admin.close()
