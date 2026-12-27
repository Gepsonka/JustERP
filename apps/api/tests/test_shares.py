"""Document sharing end to end (issue #92, slice 1).

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards. Covers: a share grants read outside any
role, ``can_write`` grants PATCH, revocation removes access, an everyone
share opens the document tenant-wide, sharing needs the ``share`` right,
grant-above-own is denied unless System Manager, and tenant B can neither
share A's documents nor see A's shares.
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
pytestmark = pytest.mark.db

MODULE = "t92"
DOC = "t92.SDoc"

READER_ROLE = "Share Reader"
PEER_ROLE = "Share Peer"
CLERK_ROLE = "Share Clerk"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"res92shr-admin-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res92 Share {tag}",
        f"r92shr-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        uuid.uuid4(),
        tenant_id,
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, role: str, tag: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"res92shr-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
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
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def share_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch shareable entity, an admin, a no-role reader, a clerk, an outsider."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop")
    tenant_id = member["tenant_id"]
    reader = await _add_user(admin, tenant_id, READER_ROLE, "reader")
    peer = await _add_user(admin, tenant_id, PEER_ROLE, "peer")
    clerk = await _add_user(admin, tenant_id, CLERK_ROLE, "clerk")
    outsider = await _make_member(admin, "stranger")
    await admin.execute("DROP TABLE IF EXISTS t92.sdoc")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", DOC)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", DOC)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", DOC)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t92")
    await create_entity_table(admin, "t92", "sdoc")
    await admin.execute("ALTER TABLE t92.sdoc ADD COLUMN title text NOT NULL")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule,"
        "  title_field, search_fields, definition)"
        " VALUES ($1, 't92', 't92.sdoc', 'Share Doc', FALSE,"
        " $2::jsonb, 'title', ARRAY['name', 'title'], $3::jsonb)",
        DOC,
        json.dumps({"series": "T92-SHR-.#####"}),
        json.dumps(
            {"entity": "SDoc", "fields": [{"name": "title", "type": "data", "required": True}]}
        ),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't92', 'data', 'Title', 'column')",
        DOC,
    )
    # Tenant Admin holds every right including share; the clerk holds
    # read + share only, so granting write is above their own rights.
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel, can_share)"
        " VALUES ($1, 'Tenant Admin', 0, 't92', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
        DOC,
    )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel, can_share)"
        " VALUES ($1, $2, 0, 't92', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE, TRUE)",
        DOC,
        CLERK_ROLE,
    )
    for module in ("core", MODULE):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    invalidate_all_cached()
    try:
        yield {
            "member": member,
            "reader": reader,
            "peer": peer,
            "clerk": clerk,
            "outsider": outsider,
            "admin": admin,
        }
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM t92.sdoc WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tid)
                for uid in (
                    member["user_id"],
                    reader["user_id"],
                    peer["user_id"],
                    clerk["user_id"],
                    outsider["user_id"],
                ):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
                for uid in (
                    member["user_id"],
                    reader["user_id"],
                    peer["user_id"],
                    clerk["user_id"],
                    outsider["user_id"],
                ):
                    await delete_identity_user(admin, uid)
                await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", DOC)
                await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", DOC)
                await admin.execute("DELETE FROM meta.entity WHERE key = $1", DOC)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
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


async def _seed_doc(app: FastAPI) -> dict[str, Any]:
    created = await _request(app, "POST", f"/api/v1/resource/{DOC}", json={"title": "Shared"})
    assert created.status_code == 201, created.text
    return dict(created.json())


async def test_share_grants_read_to_roleless_user(share_seed: dict[str, Any]) -> None:
    """A shared document is readable without any role, and revocable."""
    admin_app = _app_for(share_seed["member"], ("Tenant Admin",))
    reader_app = _app_for(share_seed["reader"], (READER_ROLE,))
    doc = await _seed_doc(admin_app)
    doc_id = doc["id"]

    before = await _request(reader_app, "GET", f"/api/v1/resource/{DOC}/{doc_id}")
    # No role grant at all: the gate denies owner-blind (403). A role read
    # grant with hidden rows would read 404 instead.
    assert before.status_code == 403, before.text

    shared = await _request(
        admin_app,
        "POST",
        "/api/v1/shares",
        json={
            "entity_key": DOC,
            "document_id": doc_id,
            "shared_with_user_id": str(share_seed["reader"]["user_id"]),
        },
    )
    assert shared.status_code == 201, shared.text
    share_id = shared.json()["id"]

    listed = await _request(reader_app, "GET", f"/api/v1/resource/{DOC}")
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [doc_id]
    fetched = await _request(reader_app, "GET", f"/api/v1/resource/{DOC}/{doc_id}")
    assert fetched.status_code == 200, fetched.text

    # Read-only: patching still needs a write grant.
    denied = await _request(
        reader_app,
        "PATCH",
        f"/api/v1/resource/{DOC}/{doc_id}",
        json={"title": "Hijacked", "version": fetched.json()["version"]},
    )
    assert denied.status_code == 403, denied.text

    revoked = await _request(admin_app, "DELETE", f"/api/v1/shares/{share_id}")
    assert revoked.status_code == 204, revoked.text
    after = await _request(reader_app, "GET", f"/api/v1/resource/{DOC}/{doc_id}")
    assert after.status_code == 403, after.text


async def test_write_share_allows_patch(share_seed: dict[str, Any]) -> None:
    """``can_write`` opens PATCH on the shared document only."""
    admin_app = _app_for(share_seed["member"], ("Tenant Admin",))
    reader_app = _app_for(share_seed["reader"], (READER_ROLE,))
    doc = await _seed_doc(admin_app)

    shared = await _request(
        admin_app,
        "POST",
        "/api/v1/shares",
        json={
            "entity_key": DOC,
            "document_id": doc["id"],
            "shared_with_user_id": str(share_seed["reader"]["user_id"]),
            "can_write": True,
        },
    )
    assert shared.status_code == 201, shared.text

    patched = await _request(
        reader_app,
        "PATCH",
        f"/api/v1/resource/{DOC}/{doc['id']}",
        json={"title": "Edited", "version": doc["version"]},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "Edited"


async def test_everyone_share_opens_document_tenant_wide(
    share_seed: dict[str, Any],
) -> None:
    """A null recipient shares with every member of the tenant."""
    admin_app = _app_for(share_seed["member"], ("Tenant Admin",))
    peer_app = _app_for(share_seed["peer"], (PEER_ROLE,))
    doc = await _seed_doc(admin_app)

    before = await _request(peer_app, "GET", f"/api/v1/resource/{DOC}/{doc['id']}")
    assert before.status_code == 403, before.text

    shared = await _request(
        admin_app,
        "POST",
        "/api/v1/shares",
        json={"entity_key": DOC, "document_id": doc["id"]},
    )
    assert shared.status_code == 201, shared.text
    assert shared.json()["shared_with_user_id"] is None

    after = await _request(peer_app, "GET", f"/api/v1/resource/{DOC}/{doc['id']}")
    assert after.status_code == 200, after.text


async def test_share_needs_share_right_and_grant_above_own_denied(
    share_seed: dict[str, Any],
) -> None:
    """Sharing gates on the share right; non-managers grant only held rights."""
    admin_app = _app_for(share_seed["member"], ("Tenant Admin",))
    reader_app = _app_for(share_seed["reader"], (READER_ROLE,))
    clerk_app = _app_for(share_seed["clerk"], (CLERK_ROLE,))
    doc = await _seed_doc(admin_app)
    payload = {
        "entity_key": DOC,
        "document_id": doc["id"],
        "shared_with_user_id": str(share_seed["reader"]["user_id"]),
    }

    without_right = await _request(reader_app, "POST", "/api/v1/shares", json=payload)
    assert without_right.status_code == 403, without_right.text

    above_own = await _request(
        clerk_app, "POST", "/api/v1/shares", json={**payload, "can_write": True}
    )
    assert above_own.status_code == 403, above_own.text

    held = await _request(clerk_app, "POST", "/api/v1/shares", json=payload)
    assert held.status_code == 201, held.text


async def test_other_tenant_cannot_share_see_or_revoke(share_seed: dict[str, Any]) -> None:
    """Tenant B can neither share A's document, see its shares nor revoke one."""
    admin_app = _app_for(share_seed["member"], ("Tenant Admin",))
    outsider_app = _app_for(share_seed["outsider"], ("Tenant Admin",))
    doc = await _seed_doc(admin_app)

    foreign = await _request(
        outsider_app,
        "POST",
        "/api/v1/shares",
        json={
            "entity_key": DOC,
            "document_id": doc["id"],
            "shared_with_user_id": str(share_seed["outsider"]["user_id"]),
        },
    )
    assert foreign.status_code == 404, foreign.text

    shares = await _request(
        outsider_app,
        "GET",
        "/api/v1/shares",
        params={"entity_key": DOC, "document_id": doc["id"]},
    )
    assert shares.status_code == 404, shares.text

    shared = await _request(
        admin_app,
        "POST",
        "/api/v1/shares",
        json={"entity_key": DOC, "document_id": doc["id"], "shared_with_user_id": None},
    )
    assert shared.status_code == 201, shared.text
    share_id = shared.json()["id"]
    revoked = await _request(outsider_app, "DELETE", f"/api/v1/shares/{share_id}")
    assert revoked.status_code == 404, revoked.text
    kept = await _request(
        admin_app, "GET", "/api/v1/shares", params={"entity_key": DOC, "document_id": doc["id"]}
    )
    assert share_id in kept.text, kept.text
