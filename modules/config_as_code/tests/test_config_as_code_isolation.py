"""Isolation suite for the optional config_as_code module (issues #106, #224).

Proves tenant isolation for the module's routes on top of the RLS safety
net, mirroring ``apps/api/tests/test_isolation.py`` for the kernel: every
route the module serves (both the stable ``api_prefix`` mount and the
default ``/api/v1/m/config_as_code`` mount) is either covered by a
scenario in :data:`ISOLATION_SCENARIOS` or listed in
:data:`ISOLATION_ALLOWLIST`, or
:func:`test_every_config_route_has_isolation_coverage` fails telling the
next developer to add a scenario.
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
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from scratch import (
    delete_widget_rows,
    disable_modules,
    drop_widget,
    ensure_widget,
)

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

WIDGET = "t99.Widget"

#: Route key ("METHOD path") -> isolation scenario test functions that
#: exercise it, for both mounts of the module router. The coverage test
#: fails if a named scenario is missing, so a route can never stay
#: "covered" by a deleted test.
ISOLATION_SCENARIOS: dict[str, tuple[str, ...]] = {
    "GET /api/v1/config/export": ("test_config_routes_are_tenant_scoped",),
    "POST /api/v1/config/plan": ("test_config_routes_are_tenant_scoped",),
    "POST /api/v1/config/apply": ("test_config_routes_are_tenant_scoped",),
    "GET /api/v1/m/config_as_code/export": ("test_config_routes_are_tenant_scoped",),
    "POST /api/v1/m/config_as_code/plan": ("test_config_routes_are_tenant_scoped",),
    "POST /api/v1/m/config_as_code/apply": ("test_config_routes_are_tenant_scoped",),
}

#: Route key -> why it carries no tenant data and needs no scenario.
ISOLATION_ALLOWLIST: dict[str, str] = {}


def _config_module_routes() -> set[str]:
    """Every ``"METHOD path"`` this module serves, from the mounted app."""
    app = create_app()
    return {
        path
        for path in set(getattr(app.state, "module_route_paths", frozenset()))
        if path.split(" ", 1)[1].startswith(("/api/v1/config", "/api/v1/m/config_as_code"))
    }


def test_every_config_route_has_isolation_coverage() -> None:
    """Every config route is covered by a scenario or allowlisted, or this fails."""
    missing = [
        name
        for names in ISOLATION_SCENARIOS.values()
        for name in names
        if not (name.startswith("test_") and callable(globals().get(name)))
    ]
    assert not missing, (
        f"ISOLATION_SCENARIOS names missing test functions: {missing}; "
        "a route can never stay covered by a deleted test"
    )
    uncovered = sorted(
        _config_module_routes() - set(ISOLATION_SCENARIOS) - set(ISOLATION_ALLOWLIST)
    )
    assert not uncovered, (
        "config routes without isolation coverage: "
        f"{uncovered}; add an isolation scenario to ISOLATION_SCENARIOS in "
        "modules/config_as_code/tests/test_config_as_code_isolation.py (and write it), "
        "or a one-line reason to ISOLATION_ALLOWLIST if the route carries no tenant data"
    )


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"cfg224-{tag}-{user_id.hex}@test.example"
    slug = f"cfg224-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"CFG224 {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
        role_id,
        tenant_id,
        "Tenant Admin",
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    for tenant in (tenant_a, tenant_b):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'config_as_code', 'enabled')",
            tenant["tenant_id"],
        )
    clear_module_enabled_cache()
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM meta.customization WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await delete_widget_rows(admin, tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1 AND name = 'IsoSupport'",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await disable_modules(admin, tenant["tenant_id"])
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant["user_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


def _ctx_for(member: dict[str, UUID]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=("Tenant Admin",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_config_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Config export/plan/apply never cross tenants, on either mount.

    A applies through the stable ``/api/v1/config`` mount; B plans and
    applies through the default ``/api/v1/m/config_as_code`` mount. B sees
    only its own export, and applying A's export to B leaves A untouched.
    """
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    document = {
        "format_version": 1,
        "kinds": {
            "roles": [{"name": "IsoSupport", "description": "Isolation support"}],
            "customizations": [
                {
                    "target": WIDGET,
                    "kind": "custom_field",
                    "payload": {"name": "x_iso", "type": "data", "label": "Iso"},
                }
            ],
        },
    }
    applied = await _request(app_a, "POST", "/api/v1/config/apply", json=document)
    assert applied.status_code == 200, applied.text
    assert applied.json()["ok"] is True

    export_a = await _request(app_a, "GET", "/api/v1/config/export")
    export_b = await _request(app_b, "GET", "/api/v1/m/config_as_code/export")
    assert export_a.status_code == 200, export_a.text
    assert export_b.status_code == 200, export_b.text
    roles_b = [item["data"]["name"] for item in export_b.json()["kinds"].get("roles", [])]
    assert "IsoSupport" not in roles_b
    targets_b = [
        item["data"]["target"] for item in export_b.json()["kinds"].get("customizations", [])
    ]
    assert WIDGET not in targets_b

    # B plans A's export on the module mount: creates, never conflicts;
    # applying changes B only.
    plan = await _request(app_b, "POST", "/api/v1/m/config_as_code/plan", json=export_a.json())
    assert plan.status_code == 200, plan.text
    assert plan.json()["errors"] == []
    assert {action["action"] for action in plan.json()["actions"]} <= {
        "create",
        "noop",
        "delete",
    }
    apply = await _request(app_b, "POST", "/api/v1/m/config_as_code/apply", json=export_a.json())
    assert apply.status_code == 200, apply.text
    assert apply.json()["ok"] is True

    def _snapshot(payload: dict[str, Any]) -> dict[str, list[Any]]:
        return {
            kind: sorted((item["identifier"], item["fingerprint"]) for item in items)
            for kind, items in payload["kinds"].items()
        }

    export_a_after = await _request(app_a, "GET", "/api/v1/config/export")
    assert export_a_after.status_code == 200, export_a_after.text
    assert _snapshot(export_a_after.json()) == _snapshot(export_a.json())
