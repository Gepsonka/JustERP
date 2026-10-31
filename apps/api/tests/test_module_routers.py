"""Module API routers under ``/api/v1/m/{module}`` (issue #32).

``crm`` ships ``GET /api/v1/m/crm/summary`` as the working example: the
same auth, tenant and rate-limit context as the generic endpoints, a 404
identical to an unknown path for tenants without the module, per-tenant
OpenAPI, and tenant-scoped counts that honour record rules.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.module_routers import clear_module_enabled_cache
from erp_api.settings import ApiSettings
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
SUMMARY = "/api/v1/m/crm/summary"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    import uuid

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"mod32-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Mod32 {tag}",
        f"m32-{tag}-{tenant_id.hex[:12]}",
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


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    import uuid

    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"mod32-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
        uuid.uuid4(),
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def tenants() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = shop["tenant_id"]
    seller = await _add_user(admin, tenant_id, "seller", "Sales User")
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    other = await _make_member(admin, "other", ["Tenant Admin"])
    # A tenant with only ``core`` enabled: ``crm`` routes are 404 for it.
    nocrm = await _make_member(admin, "nocrm", ["Tenant Admin"])
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 'core', 'enabled')",
        nocrm["tenant_id"],
    )
    try:
        yield {
            "tenant_id": tenant_id,
            "users": {
                "admin": {"tenant_id": tenant_id, "user_id": shop["user_id"]},
                "seller": seller,
                "visitor": visitor,
            },
            "other": other,
            "nocrm": nocrm,
        }
    finally:
        try:
            for tenant in (tenant_id, other["tenant_id"], nocrm["tenant_id"]):
                await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant)
            for uid in (
                shop["user_id"],
                seller["user_id"],
                visitor["user_id"],
                other["user_id"],
                nocrm["user_id"],
            ):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            for tenant in (tenant_id, other["tenant_id"], nocrm["tenant_id"]):
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant)
            for uid in (
                shop["user_id"],
                seller["user_id"],
                visitor["user_id"],
                other["user_id"],
                nocrm["user_id"],
            ):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(
    member: dict[str, UUID],
    roles: tuple[str, ...],
    settings: ApiSettings | None = None,
) -> FastAPI:
    app = create_app(settings)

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


async def _seed_customer(app: FastAPI, name: str, status: str) -> None:
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{CUSTOMER}",
        json={"customer_name": name, "status": status},
    )
    assert response.status_code == 201, response.text


async def test_summary_returns_counts_by_status(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await _seed_customer(app, "Acme", "Lead")
    await _seed_customer(app, "Globex", "Lead")
    await _seed_customer(app, "Initech", "Active")

    response = await _request(app, "GET", SUMMARY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["counts"] == {"Lead": 2, "Active": 1}
    assert body["total"] == 3


async def test_summary_requires_authentication() -> None:
    app = create_app()

    response = await _request(app, "GET", SUMMARY)

    assert response.status_code == 401


async def test_summary_requires_read_grant(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["users"]["visitor"], ("Visitor",))

    response = await _request(app, "GET", SUMMARY)

    assert response.status_code == 403
    assert response.json()["type"] == "forbidden"


async def test_summary_for_tenant_without_module_is_404(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["nocrm"], ("Tenant Admin",))

    response = await _request(app, "GET", SUMMARY)

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


async def test_summary_for_unknown_module_is_404(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))

    response = await _request(app, "GET", "/api/v1/m/nope/summary")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


async def test_summary_counts_never_include_other_tenants(
    tenants: dict[str, Any],
) -> None:
    mine = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    theirs = _app_for(tenants["other"], ("Tenant Admin",))
    await _seed_customer(mine, "Mine", "Lead")
    await _seed_customer(theirs, "Theirs", "Lead")
    await _seed_customer(theirs, "Theirs Active", "Active")

    response = await _request(mine, "GET", SUMMARY)

    assert response.status_code == 200, response.text
    assert response.json() == {"counts": {"Lead": 1}, "total": 1}


async def test_summary_applies_rate_limit(tenants: dict[str, Any]) -> None:
    settings = ApiSettings()
    settings.rate_limit_enabled = True
    settings.rate_limit_max_requests = 2
    settings.rate_limit_window_seconds = 60.0
    settings.rate_limit_tenant_max_requests = 1_000_000
    app = _app_for(tenants["users"]["seller"], ("Sales User",), settings)

    first = await _request(app, "GET", SUMMARY)
    second = await _request(app, "GET", SUMMARY)
    third = await _request(app, "GET", SUMMARY)

    assert (first.status_code, second.status_code) == (200, 200)
    assert third.status_code == 429
    assert third.headers.get("retry-after")
    assert third.json()["type"] == "rate_limited"


async def test_openapi_shows_module_route_only_for_enabling_tenant(
    tenants: dict[str, Any],
) -> None:
    enabled = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    disabled = _app_for(tenants["nocrm"], ("Tenant Admin",))

    enabled_doc = (await _request(enabled, "GET", "/api/v1/openapi.json")).json()
    disabled_doc = (await _request(disabled, "GET", "/api/v1/openapi.json")).json()

    assert SUMMARY in enabled_doc["paths"]
    operation = enabled_doc["paths"][SUMMARY]["get"]
    assert operation["tags"][0] == "crm"
    assert SUMMARY not in disabled_doc["paths"]
    assert not any(path.startswith("/api/v1/m/") for path in disabled_doc["paths"])


async def test_global_openapi_has_no_module_routes(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    assert not any(path.startswith("/api/v1/m/") for path in response.json()["paths"])


def test_module_routes_mount_with_shared_dependencies() -> None:
    """Router-level deps make context-free module routes impossible."""
    from erp_api.ratelimit import require_rate_limit

    app = create_app()
    # FastAPI 0.162 mounts includes lazily (`_IncludedRouter` entries holding
    # the original router plus the include context), so duck-type on the
    # include context instead of reaching for private route classes.
    candidates = [
        route
        for route in app.routes
        if getattr(getattr(route, "include_context", None), "prefix", "") == "/api/v1/m/crm"
    ]
    assert candidates, "crm module router is mounted"
    candidate: Any = candidates[0]
    include = candidate.include_context
    assert include.tags and include.tags[0] == "crm"
    assert include.include_in_schema is False
    mounted = {getattr(dep, "dependency", None) for dep in include.dependencies}
    assert require_rate_limit in mounted
    guards = {
        getattr(dep.dependency, "__name__", "")
        for dep in include.dependencies
        if getattr(dep, "dependency", None) is not require_rate_limit
    }
    assert any(name.startswith("require_module_enabled") for name in guards)
    original = candidate.original_router
    sub_paths = [getattr(route, "path", "") for route in original.routes]
    assert "/summary" in sub_paths
