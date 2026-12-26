"""CRM summary route tests (issue #32).

End-to-end coverage of the real ``GET /api/v1/m/crm/summary`` route from
the installed ``justerp-module-crm`` package: entry-point discovery mounts
it, the ``read`` grant gates it, tenants without the module get a 404, and
counts never cross tenant boundaries. Needs the shared local database, so
the module CI job deselects these (``-m "not db"``) and the db job runs
them.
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

SUMMARY = "/api/v1/m/crm/summary"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"crm32-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Crm32 {tag}",
        f"c32-{tag}-{tenant_id.hex[:12]}",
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
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"crm32-{tag}-{user_id.hex}@test.example")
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
    # A tenant that enabled no module: ``crm`` routes are 404 for it (strict: no rows, no modules).
    nocrm = await _make_member(admin, "nocrm", ["Tenant Admin"])
    for tenant, modules in (
        (tenant_id, ("crm",)),
        (other["tenant_id"], ("crm",)),
        (nocrm["tenant_id"], ()),
    ):
        for module in modules:
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant,
                module,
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
                await delete_identity_user(admin, uid)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    # Default app: the real entry-point discovery mounts the installed
    # ``justerp-module-crm`` package under ``/api/v1/m/crm``.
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


async def _seed_customer(app: FastAPI, name: str, status: str) -> None:
    response = await _request(
        app,
        "POST",
        "/api/v1/resource/crm.Customer",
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


async def test_summary_counts_only_customers_the_user_may_see(tenants: dict[str, Any]) -> None:
    """A User Permission for one customer limits the counts like the list (#415)."""
    boss = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await _seed_customer(boss, "Acme", "Lead")
    await _seed_customer(boss, "Globex", "Active")
    seller = tenants["users"]["seller"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
            " SELECT tenant_id, $2, 'crm.Customer', id FROM crm.customer"
            " WHERE tenant_id = $1 AND customer_name = 'Acme'",
            seller["tenant_id"],
            seller["user_id"],
        )
    finally:
        await admin.close()

    response = await _request(_app_for(seller, ("Sales User",)), "GET", SUMMARY)

    assert response.status_code == 200, response.text
    assert response.json() == {"counts": {"Lead": 1}, "total": 1}


async def test_summary_requires_read_grant(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["users"]["visitor"], ("Visitor",))

    response = await _request(app, "GET", SUMMARY)

    assert response.status_code == 403
    assert response.json()["type"] == "forbidden"


async def test_summary_for_tenant_without_module_is_404(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["nocrm"], ("Tenant Admin",))

    response = await _request(app, "GET", SUMMARY)

    assert response.status_code == 404
    assert response.json()["type"] == "not_found"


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
