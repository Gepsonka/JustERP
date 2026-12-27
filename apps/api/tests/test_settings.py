"""Singleton settings API tests (issue #37, ``ARCHITECTURE.md`` §20).

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards. A scratch module ``t37`` (never a business
module, §9.11) declares a singleton ``t37.Settings`` and a regular
``t37.Ticket`` whose ``before_insert`` hook reads
``ctx.settings("t37.Settings")``. The suite covers the lazy first-read
creation from defaults, the resource-route 400 guard, PATCH with
optimistic locking, the hook seeing the new value on the next request,
tenant isolation, defaults for tenants without a document, grant
enforcement, the ``singleton`` flag in ``GET /meta``, and the settings
paths in the per-tenant OpenAPI document.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.errors import ValidationError
from erp_core.hooks import HookRegistry
from erp_core.kernel.stored_answers import forget_answers
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI
from settings_scratch import (
    SETTINGS,
    TICKET,
    create_tables,
    delete_metadata,
    delete_rows,
    sync_metadata,
    write_module,
)

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"settings37-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Settings37 {tag}",
        f"s37-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    """Drop the process-wide engine pool after each test (fresh event loop)."""
    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed(tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    write_module(tmp_path)
    await create_tables(admin)
    await sync_metadata(admin, tmp_path)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    # Both tenants enable the scratch module (a tenant only gets modules it enabled).
    for tenant in (tenant_a, tenant_b):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 't37', 'enabled')",
            tenant["tenant_id"],
        )
    # A grantless role in tenant A: the visitor sees nothing.
    visitor_id = uuid.uuid4()
    await create_identity_user(admin, visitor_id, f"settings37-v-{visitor_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        visitor_id,
        tenant_a["tenant_id"],
    )
    visitor_role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Visitor')",
        visitor_role_id,
        tenant_a["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_a["tenant_id"],
        visitor_id,
        visitor_role_id,
    )
    visitor = {"tenant_id": tenant_a["tenant_id"], "user_id": visitor_id}
    members = {"tenant_a": tenant_a, "tenant_b": tenant_b, "visitor": visitor}
    try:
        yield members
    finally:
        try:
            await delete_rows(admin, [tenant_a["tenant_id"], tenant_b["tenant_id"]])
            await delete_metadata(admin)
            for table in (
                "t37.ticket",
                "t37.settings",
                "core.naming_counter",
                "events.outbox",
                "core.user_role",
                "core.role",
                "audit.change_log",
            ):
                for tenant in (tenant_a, tenant_b):
                    await admin.execute(
                        f"DELETE FROM {table} WHERE tenant_id = $1", tenant["tenant_id"]
                    )
            for member in (tenant_a, tenant_b, visitor):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for member in (tenant_a, tenant_b, visitor):
                await delete_identity_user(admin, member["user_id"])
        finally:
            invalidate_all_cached()
            await admin.close()


async def _ticket_hook(doc: dict[str, Any], ctx: Any) -> None:
    """Proof hook: the ticket reads the tenant's settings before insert."""
    first = await ctx.settings(SETTINGS)
    second = await ctx.settings(SETTINGS)
    assert first is second, "settings must be cached per request"
    if first.mode == "closed":
        raise ValidationError("ticket creation is disabled while settings are closed")
    doc["title"] = f"{first.mode}:{doc.get('title', '')}"


def _registries() -> EngineRegistries:
    hooks = HookRegistry()
    hooks.register(TICKET, "before_insert", _ticket_hook)
    hooks.freeze(module_order=["t37"])
    controllers = ControllerRegistry()
    controllers.freeze(module_order=["t37"])
    return EngineRegistries(
        controllers=controllers, hooks=hooks, order=("t37",), dependencies={"t37": ()}
    )


def _ctx_for(member: dict[str, Any], roles: tuple[str, ...]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, Any], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    app.state.engine_registries = _registries()
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _settings(app: FastAPI) -> httpx.Response:
    return await _request(app, "GET", f"/api/v1/settings/{SETTINGS}")


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def test_get_creates_document_from_defaults(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    response = await _settings(app)
    assert response.status_code == 200, response.text
    document = response.json()
    assert document["mode"] == "auto"
    assert document["max_open"] == 5
    # An optional field without a compiled default creates as NULL instead
    # of an explicit null the write model refuses (issue #60).
    assert document["note"] is None
    assert document["version"] == 1
    assert document["name"] == "T37-SETTINGS"

    admin = await _admin()
    try:
        count = await admin.fetchval(
            "SELECT count(*) FROM t37.settings WHERE tenant_id = $1",
            seed["tenant_a"]["tenant_id"],
        )
        assert count == 1
        # A second read returns the same row instead of creating another.
        reread = (await _settings(app)).json()
        assert reread["id"] == document["id"]
    finally:
        await admin.close()


async def test_null_empties_an_optional_setting_and_no_default_returns(
    seed: dict[str, Any],
) -> None:
    """Settings follow the rule of every document: ``null`` empties (#449)."""
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    document = (await _settings(app)).json()
    assert document["note"] is None
    for value in ("written", None):
        response = await _request(
            app,
            "PATCH",
            f"/api/v1/settings/{SETTINGS}",
            json={"version": document["version"], "note": value},
        )
        assert response.status_code == 200, response.text
        document = response.json()
        assert document["note"] == value
    assert (await _settings(app)).json()["note"] is None


async def test_resource_routes_reject_singleton(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    for method, path, payload in (
        ("GET", f"/api/v1/resource/{SETTINGS}", None),
        ("POST", f"/api/v1/resource/{SETTINGS}", {"mode": "manual"}),
        (
            "DELETE",
            f"/api/v1/resource/{SETTINGS}/00000000-0000-0000-0000-000000000000",
            {},
        ),
    ):
        response = (
            await _request(app, method, path, json=payload)
            if payload is not None
            else await _request(app, method, path)
        )
        assert response.status_code == 400, (method, path, response.text)
        assert "singleton entity" in response.json()["detail"]
        assert f"/api/v1/settings/{SETTINGS}" in response.json()["detail"]


async def test_patch_updates_with_version_and_hook_sees_new_value(
    seed: dict[str, Any],
) -> None:
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    current = (await _settings(app)).json()

    patched = await _request(
        app, "PATCH", f"/api/v1/settings/{SETTINGS}", json={"version": 1, "mode": "manual"}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["mode"] == "manual"
    assert patched.json()["version"] == 2

    stale = await _request(
        app, "PATCH", f"/api/v1/settings/{SETTINGS}", json={"version": 1, "mode": "auto"}
    )
    assert stale.status_code == 409

    created = await _request(app, "POST", f"/api/v1/resource/{TICKET}", json={"title": "Help"})
    assert created.status_code == 201, created.text
    assert created.json()["title"] == "manual:Help"

    reread = (await _settings(app)).json()
    assert reread["mode"] == "manual"
    assert current["id"] == reread["id"]


async def test_a_repeated_change_gets_the_first_answer(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    await _settings(app)
    path = f"/api/v1/settings/{SETTINGS}"
    key = {"Idempotency-Key": "save-1"}
    change = {"version": 1, "mode": "manual"}

    first = await _request(app, "PATCH", path, json=change, headers=key)
    again = await _request(app, "PATCH", path, json=change, headers=key)
    other = await _request(app, "PATCH", path, json={"version": 1, "mode": "auto"}, headers=key)

    assert first.status_code == 200, first.text
    assert again.status_code == 200, again.text
    assert again.headers["Idempotent-Replay"] == "true"
    assert again.json() == first.json()
    assert other.status_code == 422, other.text
    assert (await _settings(app)).json()["version"] == 2

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await forget_answers(
            admin,
            tenant_id=uuid.UUID(str(seed["tenant_a"]["tenant_id"])),
            entity_key=SETTINGS,
            record_id=uuid.UUID(first.json()["id"]),
        )
    finally:
        await admin.close()
    gone = await _request(app, "PATCH", path, json=change, headers=key)
    assert gone.status_code == 410, gone.text
    assert gone.json()["details"]["records"] == [{"entity": SETTINGS, "id": first.json()["id"]}]

    without = _app_for(seed["tenant_a"], ("Nobody",))
    refused = await _request(without, "PATCH", path, json=change, headers=key)
    assert refused.status_code == 403, refused.text


async def test_patch_settings_int_limits_are_400(seed: dict[str, Any]) -> None:
    """Settings PATCH shares the typed write path (issue #277, item 2)."""
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    current = (await _settings(app)).json()

    limited = await _request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": current["version"], "max_open": 3000000000},
    )
    assert limited.status_code == 400, limited.text
    assert any(error["field"] == "max_open" for error in limited.json()["errors"]), limited.text

    widened = await _request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": current["version"], "max_open": 9},
    )
    assert widened.status_code == 200, widened.text
    assert widened.json()["max_open"] == 9


async def test_hook_rejects_based_on_setting(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    patched = await _request(
        app, "PATCH", f"/api/v1/settings/{SETTINGS}", json={"version": 1, "mode": "closed"}
    )
    assert patched.status_code == 200, patched.text

    refused = await _request(app, "POST", f"/api/v1/resource/{TICKET}", json={"title": "Nope"})
    assert refused.status_code == 400
    assert "disabled" in refused.json()["detail"]


async def test_tenant_isolation_and_defaults(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"], ("Tenant Admin",))
    app_b = _app_for(seed["tenant_b"], ("Tenant Admin",))
    patched = await _request(
        app_a, "PATCH", f"/api/v1/settings/{SETTINGS}", json={"version": 1, "mode": "manual"}
    )
    assert patched.status_code == 200, patched.text

    # Tenant B has no document yet: it gets the defaults, never A's values.
    other = (await _settings(app_b)).json()
    assert other["mode"] == "auto"
    assert other["max_open"] == 5
    assert other["id"] != patched.json()["id"]

    created = await _request(app_b, "POST", f"/api/v1/resource/{TICKET}", json={"title": "B"})
    assert created.status_code == 201, created.text
    assert created.json()["title"] == "auto:B"


async def test_unknown_and_non_singleton_settings_keys(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    unknown = await _request(app, "GET", "/api/v1/settings/nope.Nope")
    assert unknown.status_code == 404

    regular = await _request(app, "GET", f"/api/v1/settings/{TICKET}")
    assert regular.status_code == 400
    assert "not a singleton" in regular.json()["detail"]


async def test_settings_requires_grants(seed: dict[str, Any]) -> None:
    visitor = _app_for(seed["visitor"], ("Visitor",))
    denied = await _settings(visitor)
    assert denied.status_code == 403

    admin = _app_for(seed["tenant_a"], ("Tenant Admin",))
    assert (await _settings(admin)).status_code == 200


async def test_meta_exposes_singleton_flag(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], ("Tenant Admin",))
    response = await _request(app, "GET", f"/api/v1/meta/{SETTINGS}")
    assert response.status_code == 200, response.text
    assert response.json()["singleton"] is True

    regular = await _request(app, "GET", f"/api/v1/meta/{TICKET}")
    assert regular.status_code == 200
    assert regular.json()["singleton"] is False


async def test_tenant_openapi_lists_settings_paths(seed: dict[str, Any]) -> None:
    admin = _app_for(seed["tenant_a"], ("Tenant Admin",))
    document = (await _request(admin, "GET", "/api/v1/openapi.json")).json()
    assert f"/api/v1/settings/{SETTINGS}" in document["paths"]

    visitor = _app_for(seed["visitor"], ("Visitor",))
    hidden = (await _request(visitor, "GET", "/api/v1/openapi.json")).json()
    assert f"/api/v1/settings/{SETTINGS}" not in hidden["paths"]


async def test_navigation_links_singleton_to_settings_form(seed: dict[str, Any]) -> None:
    """Singleton entities open their settings form, not a list (#180)."""
    admin = _app_for(seed["tenant_a"], ("Tenant Admin",))
    response = await _request(admin, "GET", "/api/v1/meta/navigation")
    assert response.status_code == 200, response.text
    by_path = {entry["path"]: entry for entry in response.json()["navigation"]}

    settings_path = f"/app/settings/{SETTINGS}"
    assert settings_path in by_path
    settings_entry = by_path[settings_path]
    assert settings_entry["singleton"] is True
    assert settings_entry["section"]
    # The singleton never also appears as a regular list entry.
    assert f"/app/{SETTINGS}" not in by_path

    ticket_entry = by_path[f"/app/{TICKET}"]
    assert "singleton" not in ticket_entry

    visitor = _app_for(seed["visitor"], ("Visitor",))
    hidden = (await _request(visitor, "GET", "/api/v1/meta/navigation")).json()
    assert all(SETTINGS not in entry["path"] for entry in hidden["navigation"])
