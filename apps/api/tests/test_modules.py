"""Module catalog and activation API tests (issue #83, ``ARCHITECTURE.md`` §9).

``GET /api/v1/modules`` is the catalog the Apps admin UI (#84) builds
on; ``POST .../enable`` / ``.../disable`` preview and apply the same
dependency closure, auto-install bridge, and cascade plans the CLI uses.
The manifests live in a throwaway ``JUSTERP_MODULES_DIR`` with neutral
scratch modules (``shop``/``stock``/``shop_stock`` — never a
business module), so the bridge acceptance case runs end to end without
touching the real distribution.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

MODULES = ("shop", "stock", "shop_stock")

_MANIFESTS = {
    "shop": (
        (
            "name: shop\ntitle: Shop\nversion: 1.0.0\napplication: true\ncategory: Shop\n"
            "summary: Quotes and orders\nicon: ShoppingCart\n"
            "provides:\n  entities: [shop.Order]\n  roles: [Shop User]\n"
        ),
    ),
    "stock": (
        (
            "name: stock\ntitle: Stock\nversion: 1.0.0\napplication: true\n"
            "category: Inventory\nsummary: Stock on hand\nicon: Boxes\n"
        ),
    ),
    "shop_stock": (
        (
            "name: shop_stock\ntitle: Shop Stock Bridge\nversion: 1.0.0\n"
            "application: false\ndepends: [shop, stock]\nauto_install: true\n"
        ),
    ),
    "spare": (
        (
            "name: spare\ntitle: Spare\nversion: 1.0.0\napplication: true\n"
            "provides:\n  entities: [spare.Part]\n  roles: [Spare Keeper]\n"
        ),
    ),
}


@pytest_asyncio.fixture
async def shop(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Scratch tenant with throwaway manifests and installed rows."""
    modules_dir = tmp_path_factory.mktemp("modules83")
    for name, (body,) in _MANIFESTS.items():
        module_dir = modules_dir / name
        module_dir.mkdir()
        (module_dir / "module.yaml").write_text(body)
    monkeypatch.setenv("JUSTERP_MODULES_DIR", str(modules_dir))

    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"mod83-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        "Mod83",
        f"m83-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin') RETURNING id",
        uuid.uuid4(),
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    for name in MODULES:
        await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", name)
    for name in MODULES:
        await admin.execute(
            "INSERT INTO meta.installed_module (name, version, state)"
            " VALUES ($1, '1.0.0', 'installed')",
            name,
        )
    try:
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        try:
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            for name in MODULES:
                await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", name)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await delete_identity_user(admin, user_id)
        finally:
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_catalog_lists_manifest_fields_and_states(shop: dict[str, Any]) -> None:
    body = (await _request(_app_for(shop, ("Tenant Admin",)), "GET", "/api/v1/modules")).json()
    by_name = {row["name"]: row for row in body}
    assert set(by_name) == {"shop", "stock", "shop_stock", "spare"}
    sales = by_name["shop"]
    assert sales["title"] == "Shop"
    assert sales["application"] is True
    assert sales["category"] == "Shop"
    assert sales["summary"] == "Quotes and orders"
    assert sales["icon"] == "ShoppingCart"
    assert sales["installed"] is True
    assert sales["enabled"] is False
    assert sales["dependents"] == []
    # ``spare`` ships a manifest but was never installed: visible, not enabling.
    assert by_name["spare"]["installed"] is False


async def test_detail_and_unknown_module(shop: dict[str, Any]) -> None:
    app = _app_for(shop, ("Tenant Admin",))
    bridge = (await _request(app, "GET", "/api/v1/modules/shop_stock")).json()
    assert bridge["depends"] == ["shop", "stock"]
    assert bridge["auto_install"] is True
    response = await _request(app, "GET", "/api/v1/modules/nope")
    assert response.status_code == 404


async def test_enable_requires_tenant_admin(shop: dict[str, Any]) -> None:
    response = await _request(
        _app_for(shop, ("Shop User",)), "POST", "/api/v1/modules/shop/enable", json={}
    )
    assert response.status_code == 403


async def test_enable_resolves_dependencies_first(shop: dict[str, Any]) -> None:
    app = _app_for(shop, ("Tenant Admin",))
    body = (await _request(app, "POST", "/api/v1/modules/shop/enable", json={})).json()
    assert body["applied"] is True
    assert body["to_enable"] == ["shop"]
    catalog = (await _request(app, "GET", "/api/v1/modules")).json()
    enabled = {row["name"] for row in catalog if row["enabled"]}
    assert {"shop"} <= enabled


async def test_sequential_enable_auto_enables_bridge(shop: dict[str, Any]) -> None:
    """The acceptance case: ``shop`` then ``stock`` enables the bridge."""
    app = _app_for(shop, ("Tenant Admin",))
    await _request(app, "POST", "/api/v1/modules/shop/enable", json={})
    preview = (
        await _request(app, "POST", "/api/v1/modules/stock/enable", json={"preview": True})
    ).json()
    assert preview["applied"] is False
    assert preview["to_enable"] == ["stock", "shop_stock"]
    # Preview changed nothing.
    catalog = (await _request(app, "GET", "/api/v1/modules")).json()
    assert {row["name"] for row in catalog if row["enabled"]} == {"shop"}
    applied = (await _request(app, "POST", "/api/v1/modules/stock/enable", json={})).json()
    assert applied["to_enable"] == ["stock", "shop_stock"]
    catalog = (await _request(app, "GET", "/api/v1/modules")).json()
    enabled = {row["name"] for row in catalog if row["enabled"]}
    assert enabled == {"shop", "stock", "shop_stock"}


async def test_enable_not_installed_is_refused(shop: dict[str, Any]) -> None:
    response = await _request(
        _app_for(shop, ("Tenant Admin",)), "POST", "/api/v1/modules/spare/enable", json={}
    )
    assert response.status_code == 400


async def test_disable_preview_conflict_and_force(shop: dict[str, Any]) -> None:
    app = _app_for(shop, ("Tenant Admin",))
    await _request(app, "POST", "/api/v1/modules/shop/enable", json={})
    await _request(app, "POST", "/api/v1/modules/stock/enable", json={})

    preview = (
        await _request(app, "POST", "/api/v1/modules/stock/disable", json={"preview": True})
    ).json()
    assert preview["applied"] is False
    assert preview["to_disable"] == ["stock", "shop_stock"]
    assert preview["unaffected"] == ["shop"]
    # Preview changed nothing.
    catalog = (await _request(app, "GET", "/api/v1/modules")).json()
    assert {row["name"] for row in catalog if row["enabled"]} == {
        "shop",
        "stock",
        "shop_stock",
    }

    conflict = await _request(app, "POST", "/api/v1/modules/stock/disable", json={})
    assert conflict.status_code == 409
    assert conflict.json()["details"]["to_disable"] == ["stock", "shop_stock"]

    forced = (
        await _request(app, "POST", "/api/v1/modules/stock/disable", json={"force": True})
    ).json()
    assert forced["applied"] is True
    assert forced["to_disable"] == ["stock", "shop_stock"]
    catalog = (await _request(app, "GET", "/api/v1/modules")).json()
    enabled = {row["name"] for row in catalog if row["enabled"]}
    assert enabled == {"shop"}


async def test_disable_core_is_rejected_as_kernel(shop: dict[str, Any]) -> None:
    app = _app_for(shop, ("Tenant Admin",))
    await _request(app, "POST", "/api/v1/modules/shop/enable", json={})
    for path in ("/api/v1/modules/core/disable", "/api/v1/modules/core/enable"):
        response = await _request(app, "POST", path, json={})
        assert response.status_code in (400, 404)
        assert "kernel" in response.text.lower() or "core" in response.text.lower()
    # The kernel guard hook (issue #360) backs the route: no core row exists.
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        rows = await admin.fetchval(
            "SELECT count(*) FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'core'",
            shop["tenant_id"],
        )
    finally:
        await admin.close()
    assert rows == 0


async def test_detail_provides_entities_roles_and_visibility(shop: dict[str, Any]) -> None:
    """Detail lists provided entities (labels) and roles, filtered by read grants.

    Entities union the manifest's ``provides.entities`` with the module's
    ``meta.entity`` rows; only entities the caller may read (the navigation
    check) are returned. Roles come from the manifest alone. A member
    without a grant — including in another tenant — sees no entities.
    """
    admin = await asyncpg.connect(ADMIN_DSN)
    other_tenant_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    await create_identity_user(admin, other_user_id, f"mod83b-{other_user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        other_tenant_id,
        "Mod83b",
        f"m83b-{other_tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        other_user_id,
        other_tenant_id,
    )
    other_role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Support') RETURNING id",
        uuid.uuid4(),
        other_tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        other_tenant_id,
        other_user_id,
        other_role_id,
    )
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label)"
        " VALUES ('shop.Order', 'shop', 'shop_order', 'Orders')"
    )
    await admin.execute(
        "INSERT INTO meta.permission (entity_key, role, module, can_read)"
        " VALUES ('shop.Order', 'Tenant Admin', 'shop', true)"
    )
    try:
        admin_app = _app_for(shop, ("Tenant Admin",))
        sales = (await _request(admin_app, "GET", "/api/v1/modules/shop")).json()
        assert sales["provides_entities"] == [{"key": "shop.Order", "label": "Orders"}]
        assert sales["provides_roles"] == ["Shop User"]

        # A member whose role has no read grant sees no entities (roles stay).
        member_app = _app_for(shop, ("Shop User",))
        member = (await _request(member_app, "GET", "/api/v1/modules/shop")).json()
        assert member["provides_entities"] == []
        assert member["provides_roles"] == ["Shop User"]

        # Same for a caller in another tenant with an ungranted role.
        other = {"tenant_id": other_tenant_id, "user_id": other_user_id}
        stranger = (
            await _request(_app_for(other, ("Support",)), "GET", "/api/v1/modules/shop")
        ).json()
        assert stranger["provides_entities"] == []
        assert stranger["enabled"] is False

        # ``spare`` is not installed and has no grants: manifest roles show,
        # declared entities are filtered out rather than leaked.
        spare = (await _request(admin_app, "GET", "/api/v1/modules/spare")).json()
        assert spare["provides_entities"] == []
        assert spare["provides_roles"] == ["Spare Keeper"]
    finally:
        await admin.execute("DELETE FROM meta.permission WHERE entity_key = 'shop.Order'")
        await admin.execute("DELETE FROM meta.entity WHERE key = 'shop.Order'")
        await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", other_tenant_id)
        await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", other_tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', other_user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", other_tenant_id)
        await delete_identity_user(admin, other_user_id)
        await admin.close()
