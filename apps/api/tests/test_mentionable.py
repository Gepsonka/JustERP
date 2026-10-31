"""Mentionable API tests (issue #168, ARCHITECTURE.md §20).

``GET /api/v1/resource/{entity}/{id}/mentionable`` backs the Activity
panel mention picker: tenant members who may read the document, with the
timeline's additive ``actor.label`` covered too. Scratch ``t68`` entity
(the ``t28`` pattern): a plain ``t68.Memo`` title document.

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards and the shared ``meta`` catalog rows are
reset.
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

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

ALPHA = "t68.Memo"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"res68api-{tag}-{user_id.hex}@test.example"
    slug = f"r68api-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res68 API {tag}",
        slug,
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
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _make_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, roles: list[str]
) -> UUID:
    """A further user on an existing tenant (roles may be empty)."""
    user_id = uuid.uuid4()
    email = f"res68api-{tag}-{user_id.hex}@test.example"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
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
    return user_id


@pytest_asyncio.fixture
async def mention_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch entity plus a tenant family with distinct visibility."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = member["tenant_id"]
    seller_id = await _make_user(admin, tenant_id, "seller", ["Sales User"])
    lone_id = await _make_user(admin, tenant_id, "lone", ["Watcher"])
    outsider = await _make_member(admin, "stranger", ["Tenant Admin"])
    await admin.execute("DROP TABLE IF EXISTS t68.memo")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", ALPHA)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", ALPHA)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", ALPHA)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t68")
    await admin.execute("SELECT core.create_entity_table('t68', 'memo', false)")
    await admin.execute("ALTER TABLE t68.memo ADD COLUMN title text")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't68', 't68.memo', 'Memo', FALSE,"
        " $2::jsonb, $3::jsonb)",
        ALPHA,
        '{"series": "T68-M-.#####"}',
        '{"entity": "Memo", "fields": [{"name": "title", "type": "data"}]}',
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't68', 'data', 'Title', 'column')",
        ALPHA,
    )
    for role, can_write in (("Tenant Admin", True), ("Sales User", False)):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, $2, 0, 't68', TRUE, $3, $3, $3, $3, $3)",
            ALPHA,
            role,
            can_write,
        )
    await admin.execute(
        'UPDATE core."user" SET display_name = $2 WHERE id = $1',
        member["user_id"],
        "Ada Admin",
    )
    await admin.execute(
        'UPDATE core."user" SET display_name = $2 WHERE id = $1', seller_id, "Sam Seller"
    )
    invalidate_all_cached()
    try:
        yield {
            "member": member,
            "seller_id": seller_id,
            "lone_id": lone_id,
            "outsider": outsider,
            "admin": admin,
        }
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tid in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM t68.memo WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.comment WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                    await admin.execute(
                        "DELETE FROM events.handler_deliveries WHERE tenant_id = $1", tid
                    )
                    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                for uid in (
                    member["user_id"],
                    seller_id,
                    lone_id,
                    outsider["user_id"],
                ):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tid in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
                for uid in (
                    member["user_id"],
                    seller_id,
                    lone_id,
                    outsider["user_id"],
                ):
                    await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
                await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", ALPHA)
                await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", ALPHA)
                await admin.execute("DELETE FROM meta.entity WHERE key = $1", ALPHA)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(tenant_id: UUID, user_id: UUID, roles: tuple[str, ...]) -> RequestContext:
    return RequestContext(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(tenant_id: UUID, user_id: UUID, roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(tenant_id, user_id, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _member_app(seed: dict[str, Any]) -> FastAPI:
    member = seed["member"]
    return _app_for(member["tenant_id"], member["user_id"], ("Tenant Admin",))


async def _make_doc(app: FastAPI, title: str) -> dict[str, Any]:
    created = await _request(app, "POST", f"/api/v1/resource/{ALPHA}", json={"title": title})
    assert created.status_code == 201, created.text
    return created.json()  # type: ignore[no-any-return]


async def test_mentionable_lists_readers(mention_seed: dict[str, Any]) -> None:
    """Only members who may read the document are listed, with labels."""
    app = _member_app(mention_seed)
    member = mention_seed["member"]
    doc = await _make_doc(app, "Mention me")

    response = await _request(app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    by_id = {item["id"]: item["label"] for item in items}
    assert by_id[str(member["user_id"])] == "Ada Admin"
    assert by_id[str(mention_seed["seller_id"])] == "Sam Seller"
    # The Watcher role has no grants: cannot read, so never listed.
    assert str(mention_seed["lone_id"]) not in by_id
    # The other tenant's admin is never listed here.
    assert str(mention_seed["outsider"]["user_id"]) not in by_id
    assert len(items) <= 20


async def test_mentionable_query_filters(mention_seed: dict[str, Any]) -> None:
    """q matches display names case-insensitively; misses return []."""
    app = _member_app(mention_seed)
    doc = await _make_doc(app, "Query doc")

    matched = await _request(
        app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable", params={"q": "sam"}
    )
    assert matched.status_code == 200, matched.text
    assert [item["label"] for item in matched.json()["items"]] == ["Sam Seller"]

    upper = await _request(
        app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable", params={"q": "ADA"}
    )
    assert upper.status_code == 200, upper.text
    assert [item["label"] for item in upper.json()["items"]] == ["Ada Admin"]

    missing = await _request(
        app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable", params={"q": "zzz-nope"}
    )
    assert missing.status_code == 200, missing.text
    assert missing.json() == {"items": []}


async def test_mentionable_limit_validation(mention_seed: dict[str, Any]) -> None:
    """limit outside 1..20 is a 400 naming the field; limit caps rows."""
    app = _member_app(mention_seed)
    doc = await _make_doc(app, "Limit doc")

    for bad in (0, 21):
        response = await _request(
            app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable", params={"limit": bad}
        )
        assert response.status_code == 400, response.text
        assert response.json()["errors"][0]["field"] == "limit"

    one = await _request(
        app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable", params={"limit": 1}
    )
    assert one.status_code == 200, one.text
    assert len(one.json()["items"]) == 1


async def test_mentionable_hidden_document(mention_seed: dict[str, Any]) -> None:
    """A document hidden from the caller reads as 404, never an empty list."""
    app = _member_app(mention_seed)
    member = mention_seed["member"]
    doc = await _make_doc(app, "Hidden doc")

    outsider = mention_seed["outsider"]
    stranger = _app_for(outsider["tenant_id"], outsider["user_id"], ("Tenant Admin",))
    response = await _request(stranger, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable")
    assert response.status_code == 404, response.text

    visitor = _app_for(member["tenant_id"], mention_seed["lone_id"], ("Watcher",))
    denied = await _request(visitor, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/mentionable")
    assert denied.status_code == 403, denied.text


async def test_mentionable_never_cross_tenant(mention_seed: dict[str, Any]) -> None:
    """Each tenant's picker only ever sees its own members."""
    outsider = mention_seed["outsider"]
    stranger = _app_for(outsider["tenant_id"], outsider["user_id"], ("Tenant Admin",))

    foreign = await _make_doc(stranger, "Stranger doc")
    response = await _request(
        stranger, "GET", f"/api/v1/resource/{ALPHA}/{foreign['id']}/mentionable"
    )
    assert response.status_code == 200, response.text
    ids = [item["id"] for item in response.json()["items"]]
    assert str(outsider["user_id"]) in ids
    assert str(mention_seed["member"]["user_id"]) not in ids
    assert str(mention_seed["seller_id"]) not in ids


async def test_timeline_carries_actor_labels(mention_seed: dict[str, Any]) -> None:
    """Timeline items add actor.label without changing the old shape."""
    app = _member_app(mention_seed)
    member = mention_seed["member"]
    doc = await _make_doc(app, "Labelled doc")

    response = await _request(app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/timeline")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert items != []
    created = next(item for item in items if item["kind"] == "created")
    assert created["actor"] == {"id": str(member["user_id"]), "label": "Ada Admin"}


async def test_comment_items_carry_author_labels(mention_seed: dict[str, Any]) -> None:
    """Comment CRUD resolves author display names, additively.

    Named authors get ``author: {id, label}``; authors without a display
    name keep the old ``{id}`` shape so older clients keep working.
    """
    member = mention_seed["member"]
    admin_app = _member_app(mention_seed)
    seller_id = mention_seed["seller_id"]
    seller_app = _app_for(member["tenant_id"], seller_id, ("Sales User",))
    doc = await _make_doc(admin_app, "Author labels")
    comments_url = f"/api/v1/resource/{ALPHA}/{doc['id']}/comments"

    created = await _request(seller_app, "POST", comments_url, json={"body": "hi"})
    assert created.status_code == 201, created.text
    comment = created.json()
    assert comment["author"] == {"id": str(seller_id), "label": "Sam Seller"}

    listed = await _request(seller_app, "GET", comments_url)
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"][0]["author"] == {"id": str(seller_id), "label": "Sam Seller"}

    patched = await _request(
        seller_app, "PATCH", f"{comments_url}/{comment['id']}", json={"body": "hi!"}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["author"] == {"id": str(seller_id), "label": "Sam Seller"}

    await mention_seed["admin"].execute(
        'UPDATE core."user" SET display_name = NULL WHERE id = $1', seller_id
    )
    anonymous = await _request(seller_app, "POST", comments_url, json={"body": "yo"})
    assert anonymous.status_code == 201, anonymous.text
    assert anonymous.json()["author"] == {"id": str(seller_id)}
