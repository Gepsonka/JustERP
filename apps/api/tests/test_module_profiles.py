"""Module profile tests (issue #92, slice 1).

A ``core.module_profile`` blocking ``t99`` hides the scratch entity from
navigation and denies every API path with 403 — whatever the roles allow —
while other tenants and unassigned users keep access.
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
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from scratch import (
    disable_modules,
    drop_widget,
    enable_modules,
    ensure_widget,
)

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

WIDGET = "t99.Widget"


async def _make_tenant(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    seller_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        admin_id,
        f"mp92-{tag}-admin-{admin_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        seller_id,
        f"mp92-{tag}-seller-{seller_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"MP92 {tag}",
        f"mp92-{tag}-{tenant_id.hex[:12]}",
    )
    for user_id in (admin_id, seller_id):
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
    role_ids = {}
    for role in ("Tenant Admin", "Sales User"):
        role_ids[role] = await admin.fetchval(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
            uuid.uuid4(),
            tenant_id,
            role,
        )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        admin_id,
        role_ids["Tenant Admin"],
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        seller_id,
        role_ids["Sales User"],
    )
    return {"tenant_id": tenant_id, "admin_id": admin_id, "seller_id": seller_id}


@pytest_asyncio.fixture
async def setup() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_tenant(admin, "a")
    tenant_b = await _make_tenant(admin, "b")
    for tenant in (tenant_a, tenant_b):
        await enable_modules(admin, tenant["tenant_id"])
    profile_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.module_profile (id, tenant_id, name, blocked_modules)"
        " VALUES ($1, $2, 'No Widgets', $3)",
        profile_id,
        tenant_a["tenant_id"],
        ["t99"],
    )
    await admin.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id)"
        " VALUES ($1, $2, $3)",
        tenant_a["tenant_id"],
        tenant_a["seller_id"],
        profile_id,
    )
    try:
        yield {"a": tenant_a, "b": tenant_b, "profile_id": profile_id, "admin": admin}
    finally:
        try:
            await admin.execute(
                "DELETE FROM core.user_module_profile WHERE tenant_id = $1",
                tenant_a["tenant_id"],
            )
            await admin.execute(
                "DELETE FROM core.module_profile WHERE tenant_id = $1", tenant_a["tenant_id"]
            )
            for tenant in (tenant_a, tenant_b):
                tenant_id = tenant["tenant_id"]
                await admin.execute("DELETE FROM t99.widget WHERE tenant_id = $1", tenant_id)
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id
                )
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
                await disable_modules(admin, tenant_id)
                for uid in (tenant["admin_id"], tenant["seller_id"]):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                for uid in (tenant["admin_id"], tenant["seller_id"]):
                    await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(tenant_id: UUID, user_id: UUID, roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(user_id),
            tenant_id=str(tenant_id),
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


def _paths(body: dict[str, Any]) -> set[str]:
    return {entry["path"] for entry in body["navigation"]}


async def test_blocked_module_hidden_from_navigation(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    seller_app = _app_for(tenant["tenant_id"], tenant["seller_id"], ("Sales User",))
    body = (await _request(seller_app, "GET", "/api/v1/meta/navigation")).json()
    assert f"/app/{WIDGET}" not in _paths(body)
    assert "t99" not in body["enabled_modules"]
    admin_app = _app_for(tenant["tenant_id"], tenant["admin_id"], ("Tenant Admin",))
    admin_body = (await _request(admin_app, "GET", "/api/v1/meta/navigation")).json()
    assert f"/app/{WIDGET}" in _paths(admin_body)


async def test_blocked_module_api_returns_403(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    seller_app = _app_for(tenant["tenant_id"], tenant["seller_id"], ("Sales User",))
    listed = await _request(seller_app, "GET", f"/api/v1/resource/{WIDGET}")
    assert listed.status_code == 403
    meta = await _request(seller_app, "GET", f"/api/v1/meta/{WIDGET}")
    assert meta.status_code == 403
    admin_app = _app_for(tenant["tenant_id"], tenant["admin_id"], ("Tenant Admin",))
    assert (await _request(admin_app, "GET", f"/api/v1/resource/{WIDGET}")).status_code == 200


async def test_blocked_module_write_returns_403(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    seller_app = _app_for(tenant["tenant_id"], tenant["seller_id"], ("Sales User",))
    # Sales User holds the create grant on the scratch entity: only the
    # module profile stands between the call and a 201.
    created = await _request(
        seller_app, "POST", f"/api/v1/resource/{WIDGET}", json={"widget_name": "Nope"}
    )
    assert created.status_code == 403


async def test_unassign_restores_access(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    await setup["admin"].execute(
        "DELETE FROM core.user_module_profile WHERE tenant_id = $1", tenant["tenant_id"]
    )
    seller_app = _app_for(tenant["tenant_id"], tenant["seller_id"], ("Sales User",))
    assert (await _request(seller_app, "GET", f"/api/v1/resource/{WIDGET}")).status_code == 200
    body = (await _request(seller_app, "GET", "/api/v1/meta/navigation")).json()
    assert f"/app/{WIDGET}" in _paths(body)


async def test_other_tenant_unaffected(setup: dict[str, Any]) -> None:
    tenant = setup["b"]
    seller_app = _app_for(tenant["tenant_id"], tenant["seller_id"], ("Sales User",))
    assert (await _request(seller_app, "GET", f"/api/v1/resource/{WIDGET}")).status_code == 200
    body = (await _request(seller_app, "GET", "/api/v1/meta/navigation")).json()
    assert f"/app/{WIDGET}" in _paths(body)
