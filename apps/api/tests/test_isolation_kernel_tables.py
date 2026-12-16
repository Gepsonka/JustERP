"""Two tenants for the kernel tables no generic entity serves (issue #343).

Without row-level security, each of these tables is isolated only by the
engine code that owns it. Tenant B's rows are seeded directly; tenant A then
goes through the owning API or service and must never see, change or reuse
them:

- ``core.role`` / ``core.user_role``: the access API (roles, members);
- ``meta.customization``: the compiled metadata and the customization list;
- ``meta.tenant_module``: the module catalogue and enable/disable;
- ``core.invitation``: the invitation list and revoke;
- the queue-backed ``events.handler_deliveries``: the worker's idempotency
  claim (B's finished delivery never makes A's identical event "done").

Every request also fails on a 5xx, which is how a runtime guard refusal
surfaces.
"""

from __future__ import annotations

import json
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
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import create_identity_user, delete_identity_user
from erp_worker.runner import _claim_delivery
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

COMPANY = "core.Company"


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id, user_id, role_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await create_identity_user(admin, user_id, f"iso343k-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Iso343k {tag}",
        f"iso343k-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id, display_name) VALUES ($1, $2, $3)',
        user_id,
        tenant_id,
        f"ISOK-{tag}-user",
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id, "role_id": role_id}


async def _cleanup(admin: asyncpg.Connection, tenants: list[dict[str, UUID]]) -> None:
    ids = [t["tenant_id"] for t in tenants]
    tables = await admin.fetch(
        "SELECT c.table_schema, c.table_name FROM information_schema.columns c"
        " JOIN information_schema.tables t ON t.table_schema = c.table_schema"
        " AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'"
        " WHERE c.column_name = 'tenant_id'"
        " AND c.table_schema NOT IN ('pg_catalog', 'information_schema')"
    )
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = replica")
        for row in tables:
            await admin.execute(
                f'DELETE FROM "{row["table_schema"]}"."{row["table_name"]}"'  # noqa: S608 catalogue names
                " WHERE tenant_id = ANY($1::uuid[])",
                ids,
            )
        await admin.execute(
            'DELETE FROM core."user" WHERE id = ANY($1::uuid[])', [t["user_id"] for t in tenants]
        )
        await admin.execute("DELETE FROM core.tenant WHERE id = ANY($1::uuid[])", ids)
    for tenant in tenants:
        await delete_identity_user(admin, tenant["user_id"])


@pytest_asyncio.fixture
async def pair() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    try:
        yield {"a": tenant_a, "b": tenant_b, "admin": admin}
    finally:
        try:
            await _cleanup(admin, [tenant_a, tenant_b])
        finally:
            invalidate_all_cached()
            invalidate_feature_cache()
            await admin.close()


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


def _client(member: dict[str, UUID]) -> httpx.AsyncClient:
    async def _no_server_errors(response: httpx.Response) -> None:
        await response.aread()
        assert response.status_code < 500, f"{response.request.url.path}: {response.text}"

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app_for(member)),
        base_url="http://test",
        event_hooks={"response": [_no_server_errors]},
    )


async def test_roles_and_memberships_stay_in_their_tenant(pair: dict[str, Any]) -> None:
    admin: asyncpg.Connection = pair["admin"]
    b = pair["b"]
    foreign_role = await admin.fetchval(
        "INSERT INTO core.role (tenant_id, name) VALUES ($1, 'ISOK-B-role') RETURNING id",
        b["tenant_id"],
    )
    async with _client(pair["a"]) as client:
        roles = await client.get("/api/v1/access/roles")
        assert roles.status_code == 200
        assert "ISOK-B-role" not in roles.text
        assert str(b["role_id"]) not in roles.text
        users = await client.get("/api/v1/access/users")
        assert users.status_code == 200
        assert str(pair["a"]["user_id"]) in users.text
        assert str(b["user_id"]) not in users.text
        patched = await client.patch(
            f"/api/v1/access/roles/{foreign_role}", json={"description": "hijacked"}
        )
        assert patched.status_code == 404
        deleted = await client.delete(f"/api/v1/access/roles/{foreign_role}")
        assert deleted.status_code == 404
    row = await admin.fetchrow("SELECT description FROM core.role WHERE id = $1", foreign_role)
    assert row is not None
    assert row["description"] != "hijacked"


async def test_customizations_stay_in_their_tenant(pair: dict[str, Any]) -> None:
    admin: asyncpg.Connection = pair["admin"]
    b = pair["b"]
    customization_id = await admin.fetchval(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'custom_field', $3::jsonb) RETURNING id",
        b["tenant_id"],
        COMPANY,
        json.dumps({"name": "x_isok_b", "type": "data", "label": "ISOK B only"}),
    )
    invalidate_all_cached()
    async with _client(pair["a"]) as client:
        meta = await client.get(f"/api/v1/meta/{COMPANY}")
        assert meta.status_code == 200
        assert "x_isok_b" not in meta.text
        listed = await client.get(f"/api/v1/meta/{COMPANY}/customizations")
        assert listed.status_code == 200
        assert str(customization_id) not in listed.text
        assert "x_isok_b" not in listed.text
    # The control: tenant B's own compile does carry the field.
    async with _client(b) as client:
        meta_b = await client.get(f"/api/v1/meta/{COMPANY}")
        assert meta_b.status_code == 200
        assert "x_isok_b" in meta_b.text


async def test_module_enablement_stays_in_its_tenant(pair: dict[str, Any]) -> None:
    admin: asyncpg.Connection = pair["admin"]
    a, b = pair["a"], pair["b"]
    module = await admin.fetchval(
        "SELECT name FROM meta.installed_module WHERE name <> 'core' ORDER BY name LIMIT 1"
    )
    assert module is not None, "the test needs an installed optional module; none is installed"
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
        b["tenant_id"],
        module,
    )
    invalidate_feature_cache()
    async with _client(a) as client:
        listed = await client.get("/api/v1/modules")
        assert listed.status_code == 200
        state = {item["name"]: item["enabled"] for item in listed.json()}
        assert state[module] is False, f"B's enablement leaked into A: {module}"
    async with _client(b) as client:
        listed_b = await client.get("/api/v1/modules")
        assert {item["name"]: item["enabled"] for item in listed_b.json()}[module] is True
    rows = await admin.fetch(
        "SELECT tenant_id FROM meta.tenant_module WHERE module = $1 AND tenant_id = ANY($2)",
        module,
        [a["tenant_id"], b["tenant_id"]],
    )
    assert [r["tenant_id"] for r in rows] == [b["tenant_id"]]


async def test_invitations_stay_in_their_tenant(pair: dict[str, Any]) -> None:
    admin: asyncpg.Connection = pair["admin"]
    b = pair["b"]
    invitation_id = await admin.fetchval(
        "INSERT INTO core.invitation (tenant_id, email) VALUES ($1, $2) RETURNING id",
        b["tenant_id"],
        f"isok-b-{uuid.uuid4().hex}@test.example",
    )
    async with _client(pair["a"]) as client:
        listed = await client.get("/api/v1/invitations")
        assert listed.status_code == 200
        assert str(invitation_id) not in listed.text
        revoked = await client.post(f"/api/v1/invitations/{invitation_id}/revoke")
        assert revoked.status_code == 404
    status = await admin.fetchval("SELECT status FROM core.invitation WHERE id = $1", invitation_id)
    assert status == "pending"


async def test_handler_deliveries_stay_in_their_tenant(pair: dict[str, Any]) -> None:
    """B's finished delivery of an event id never marks A's delivery done."""
    admin: asyncpg.Connection = pair["admin"]
    a, b = pair["a"], pair["b"]
    event_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO events.handler_deliveries"
        " (tenant_id, handler, event_id, attempts, finished_at)"
        " VALUES ($1, 'isok.handler', $2, 1, now())",
        b["tenant_id"],
        event_id,
    )
    async with engine_transaction_for_job(tenant_id=a["tenant_id"]) as tx:
        outcome = await _claim_delivery(
            tx.connection,
            tenant_id=a["tenant_id"],
            handler="isok.handler",
            event_id=event_id,
            attempts=1,
        )
    assert outcome == "run"
    async with engine_transaction_for_job(tenant_id=b["tenant_id"]) as tx:
        again = await _claim_delivery(
            tx.connection,
            tenant_id=b["tenant_id"],
            handler="isok.handler",
            event_id=event_id,
            attempts=2,
        )
    assert again == "done"


async def test_removed_member_is_not_listed(pair: dict[str, Any]) -> None:
    """``tenant_member`` keeps history; a member without a role here is not listed."""
    admin: asyncpg.Connection = pair["admin"]
    a = pair["a"]
    former, role_id = uuid.uuid4(), uuid.uuid4()
    await create_identity_user(admin, former, f"isok-former-{former.hex}@test.example")
    try:
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id, display_name) VALUES ($1, $2, $3)',
            former,
            a["tenant_id"],
            "ISOK-former",
        )
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'ISOK-temp')",
            role_id,
            a["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            a["tenant_id"],
            former,
            role_id,
        )
        async with _client(a) as client:
            listed = await client.get("/api/v1/access/users")
            assert str(former) in listed.text, "control: a current member is listed"
        # Removal drops the roles; the tenant_member row stays as history.
        await admin.execute(
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
            a["tenant_id"],
            former,
        )
        async with _client(a) as client:
            listed = await client.get("/api/v1/access/users")
            assert listed.status_code == 200
            assert str(former) not in listed.text
    finally:
        await admin.execute(
            "DELETE FROM core.tenant_member WHERE tenant_id = $1 AND user_id = $2",
            a["tenant_id"],
            former,
        )
        await admin.execute('DELETE FROM core."user" WHERE id = $1', former)
        await delete_identity_user(admin, former)
