"""Permission inspector end to end (issue #92, slice 1).

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards. Covers the fixture matrix: role grants,
owner-only grants, hidden documents (record/user-permission filters),
shares, module-profile blocks, and the tenant-admin gate (caller must be
an admin, foreign users never resolve).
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
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
pytestmark = pytest.mark.db

MODULE = "t92"
ORG = "t92.InspOrg"
DOC = "t92.InspDoc"

CLERK_ROLE = "Insp Clerk"
READER_ROLE = "Insp Reader"
OWNER_ROLE = "Insp Owner"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"res92insp-admin-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res92 Insp {tag}",
        f"r92insp-{tag}-{tenant_id.hex[:12]}",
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
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"res92insp-{tag}-{user_id.hex}@test.example",
    )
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
async def insp_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch org/doc entities, an admin, a clerk, an owner, a reader."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop")
    tenant_id = member["tenant_id"]
    clerk = await _add_user(admin, tenant_id, CLERK_ROLE, "clerk")
    reader = await _add_user(admin, tenant_id, READER_ROLE, "reader")
    owner = await _add_user(admin, tenant_id, OWNER_ROLE, "owner")
    outsider = await _make_member(admin, "stranger")
    await admin.execute("DROP TABLE IF EXISTS t92.inspdoc")
    await admin.execute("DROP TABLE IF EXISTS t92.insporg")
    for key in (ORG, DOC):
        await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", key)
        await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", key)
        await admin.execute("DELETE FROM meta.entity WHERE key = $1", key)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t92")
    await admin.execute("SELECT core.create_entity_table('t92', 'insporg', false)")
    await admin.execute("ALTER TABLE t92.insporg ADD COLUMN org_name text NOT NULL")
    await admin.execute("SELECT core.create_entity_table('t92', 'inspdoc', false)")
    await admin.execute(
        "ALTER TABLE t92.inspdoc ADD COLUMN title text NOT NULL, ADD COLUMN org uuid"
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule,"
        "  title_field, search_fields, definition)"
        " VALUES ($1, 't92', 't92.insporg', 'Insp Org', FALSE,"
        " $2::jsonb, 'org_name', ARRAY['name', 'org_name'], $3::jsonb)",
        ORG,
        json.dumps({"series": "T92-INO-.#####"}),
        json.dumps(
            {
                "entity": "InspOrg",
                "fields": [{"name": "org_name", "type": "data", "required": True}],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule,"
        "  title_field, search_fields, definition)"
        " VALUES ($1, 't92', 't92.inspdoc', 'Insp Doc', FALSE,"
        " $2::jsonb, 'title', ARRAY['name', 'title'], $3::jsonb)",
        DOC,
        json.dumps({"series": "T92-IND-.#####"}),
        json.dumps(
            {
                "entity": "InspDoc",
                "fields": [
                    {"name": "title", "type": "data", "required": True},
                    {"name": "org", "type": "link", "target": ORG},
                ],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'org_name', 't92', 'data', 'Org name', 'column')",
        ORG,
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't92', 'data', 'Title', 'column'),"
        " ($1, 'org', 't92', 'link', 'Org', 'column')",
        DOC,
    )
    for entity_key in (ORG, DOC):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel,"
            "  can_share)"
            " VALUES ($1, 'Tenant Admin', 0, 't92', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
            entity_key,
        )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, $2, 0, 't92', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)",
        ORG,
        CLERK_ROLE,
    )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, $2, 0, 't92', TRUE, TRUE, TRUE, FALSE, FALSE, FALSE)",
        DOC,
        CLERK_ROLE,
    )
    # Owner-only read: the Inspector owner sees only documents they created.
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module, if_owner,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, $2, 0, 't92', TRUE, TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)",
        DOC,
        OWNER_ROLE,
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
            "clerk": clerk,
            "reader": reader,
            "owner": owner,
            "outsider": outsider,
            "admin": admin,
        }
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute(
                        "DELETE FROM core.user_module_profile WHERE tenant_id = $1", tid
                    )
                    await admin.execute("DELETE FROM core.module_profile WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tid)
                    await admin.execute(
                        "DELETE FROM core.user_permission WHERE tenant_id = $1", tid
                    )
                    await admin.execute("DELETE FROM t92.inspdoc WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM t92.insporg WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tid)
                for uid in (
                    member["user_id"],
                    clerk["user_id"],
                    reader["user_id"],
                    owner["user_id"],
                    outsider["user_id"],
                ):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
                for uid in (
                    member["user_id"],
                    clerk["user_id"],
                    reader["user_id"],
                    owner["user_id"],
                    outsider["user_id"],
                ):
                    await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
                for key in (ORG, DOC):
                    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", key)
                    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", key)
                    await admin.execute("DELETE FROM meta.entity WHERE key = $1", key)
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


async def _seed_orgs_and_docs(app: FastAPI) -> dict[str, Any]:
    org_a = await _request(app, "POST", f"/api/v1/resource/{ORG}", json={"org_name": "Acme"})
    assert org_a.status_code == 201, org_a.text
    org_b = await _request(app, "POST", f"/api/v1/resource/{ORG}", json={"org_name": "Globex"})
    assert org_b.status_code == 201, org_b.text
    doc_a = await _request(
        app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Doc A", "org": org_a.json()["id"]},
    )
    assert doc_a.status_code == 201, doc_a.text
    doc_b = await _request(
        app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Doc B", "org": org_b.json()["id"]},
    )
    assert doc_b.status_code == 201, doc_b.text
    return {
        "org_a": org_a.json(),
        "org_b": org_b.json(),
        "doc_a": doc_a.json(),
        "doc_b": doc_b.json(),
    }


async def _inspect(
    app: FastAPI,
    *,
    user_id: str,
    entity_key: str = DOC,
    right: str = "read",
    document_id: str | None = None,
) -> httpx.Response:
    params: dict[str, str] = {"user_id": user_id, "entity_key": entity_key, "right": right}
    if document_id is not None:
        params["document_id"] = document_id
    return await _request(app, "GET", "/api/v1/permissions/inspect", params=params)


def _layer(body: dict[str, Any], name: str) -> dict[str, Any]:
    for layer in body["layers"]:
        if layer["layer"] == name:
            return dict(layer)
    raise AssertionError(f"missing layer {name} in {body['layers']}")


async def test_inspect_role_grant_and_hidden_document(insp_seed: dict[str, Any]) -> None:
    """Role rights allow; the User Permission filter hides the other org's doc."""
    admin_app = _app_for(insp_seed["member"], ("Tenant Admin",))
    admin: asyncpg.Connection = insp_seed["admin"]
    seeded = await _seed_orgs_and_docs(admin_app)
    await admin.execute(
        "INSERT INTO core.user_permission"
        " (tenant_id, user_id, entity_key, value, apply_to_all)"
        " VALUES ($1, $2, $3, $4, TRUE)",
        insp_seed["member"]["tenant_id"],
        insp_seed["clerk"]["user_id"],
        ORG,
        UUID(seeded["org_a"]["id"]),
    )

    visible = await _inspect(
        admin_app,
        user_id=str(insp_seed["clerk"]["user_id"]),
        document_id=seeded["doc_a"]["id"],
    )
    assert visible.status_code == 200, visible.text
    body = visible.json()
    assert body["allowed"] is True
    assert _layer(body, "role_rights")["effect"] == "allow"
    assert _layer(body, "document_visibility")["effect"] == "allow"

    hidden = await _inspect(
        admin_app,
        user_id=str(insp_seed["clerk"]["user_id"]),
        document_id=seeded["doc_b"]["id"],
    )
    assert hidden.status_code == 200, hidden.text
    hidden_body = hidden.json()
    assert hidden_body["allowed"] is False
    assert _layer(hidden_body, "role_rights")["effect"] == "allow"
    assert _layer(hidden_body, "user_permissions")["effect"] == "deny"
    assert _layer(hidden_body, "document_visibility")["effect"] == "deny"


async def test_inspect_owner_only_grant(insp_seed: dict[str, Any]) -> None:
    """An if-owner grant allows the owner's document and denies the other."""
    admin_app = _app_for(insp_seed["member"], ("Tenant Admin",))
    owner_app = _app_for(insp_seed["owner"], (OWNER_ROLE,))
    admin: asyncpg.Connection = insp_seed["admin"]
    seeded = await _seed_orgs_and_docs(admin_app)
    mine = await _request(
        owner_app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Mine", "org": seeded["org_a"]["id"]},
    )
    # The owner role cannot create: seed the row as admin, then reassign.
    assert mine.status_code == 403, mine.text
    await admin.execute(
        "UPDATE t92.inspdoc SET owner_id = $1 WHERE id = $2",
        insp_seed["owner"]["user_id"],
        UUID(seeded["doc_a"]["id"]),
    )

    allowed = await _inspect(
        admin_app,
        user_id=str(insp_seed["owner"]["user_id"]),
        document_id=seeded["doc_a"]["id"],
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["allowed"] is True
    assert _layer(allowed.json(), "if_owner")["effect"] == "allow"

    denied = await _inspect(
        admin_app,
        user_id=str(insp_seed["owner"]["user_id"]),
        document_id=seeded["doc_b"]["id"],
    )
    assert denied.status_code == 200, denied.text
    assert denied.json()["allowed"] is False
    assert _layer(denied.json(), "if_owner")["effect"] == "deny"


async def test_inspect_share_grant_for_roleless_user(insp_seed: dict[str, Any]) -> None:
    """A share allows a user with no role grant; role_rights still denies."""
    admin_app = _app_for(insp_seed["member"], ("Tenant Admin",))
    seeded = await _seed_orgs_and_docs(admin_app)
    shared = await _request(
        admin_app,
        "POST",
        "/api/v1/shares",
        json={
            "entity_key": DOC,
            "document_id": seeded["doc_a"]["id"],
            "shared_with_user_id": str(insp_seed["reader"]["user_id"]),
        },
    )
    assert shared.status_code == 201, shared.text

    result = await _inspect(
        admin_app,
        user_id=str(insp_seed["reader"]["user_id"]),
        document_id=seeded["doc_a"]["id"],
    )
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["allowed"] is True
    assert _layer(body, "role_rights")["effect"] == "deny"
    assert _layer(body, "shares")["effect"] == "allow"
    assert _layer(body, "shares")["detail"]["applies_to_document"] is True

    other = await _inspect(
        admin_app,
        user_id=str(insp_seed["reader"]["user_id"]),
        document_id=seeded["doc_b"]["id"],
    )
    assert other.json()["allowed"] is False


async def test_inspect_module_profile_deny(insp_seed: dict[str, Any]) -> None:
    """A module profile blocking the entity's module denies the action."""
    admin_app = _app_for(insp_seed["member"], ("Tenant Admin",))
    admin: asyncpg.Connection = insp_seed["admin"]
    seeded = await _seed_orgs_and_docs(admin_app)
    profile_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.module_profile (id, tenant_id, name, blocked_modules)"
        " VALUES ($1, $2, 'No T92', ARRAY['t92'])",
        profile_id,
        insp_seed["member"]["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        insp_seed["member"]["tenant_id"],
        insp_seed["clerk"]["user_id"],
        profile_id,
    )

    result = await _inspect(
        admin_app,
        user_id=str(insp_seed["clerk"]["user_id"]),
        document_id=seeded["doc_a"]["id"],
    )
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["allowed"] is False
    assert _layer(body, "module_profile")["effect"] == "deny"


async def test_inspect_gates_caller_and_tenant(insp_seed: dict[str, Any]) -> None:
    """Non-admin callers get 403; foreign users and bad inputs 404/400."""
    admin_app = _app_for(insp_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(insp_seed["clerk"], (CLERK_ROLE,))

    forbidden = await _inspect(clerk_app, user_id=str(insp_seed["clerk"]["user_id"]))
    assert forbidden.status_code == 403, forbidden.text

    foreign = await _inspect(admin_app, user_id=str(insp_seed["outsider"]["user_id"]))
    assert foreign.status_code == 404, foreign.text

    unknown_entity = await _inspect(
        admin_app, user_id=str(insp_seed["clerk"]["user_id"]), entity_key="nope.Nope"
    )
    assert unknown_entity.status_code in (400, 404), unknown_entity.text

    unknown_right = await _inspect(
        admin_app, user_id=str(insp_seed["clerk"]["user_id"]), right="teleport"
    )
    assert unknown_right.status_code == 400, unknown_right.text
