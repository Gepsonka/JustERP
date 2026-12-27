"""Timeline API tests (issue #28, ARCHITECTURE.md §19).

``GET /api/v1/resource/{entity}/{id}/timeline`` over scratch ``t28``
entities (the ``t24`` pattern from the child-table suite): a submittable
``t28.Order`` parent with a ``lines`` table field, a ``notes`` custom
field hidden above permlevel 0, and a ``t28.OrderLine`` child.

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards and the shared ``meta`` catalog rows are
reset, because the audit hook fires on catalog writes too.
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
from erp_api.resource.timeline import _change_entries
from erp_core.data import Table, TenantConnection, insert
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.kernel.audit import audit_actor, audit_table
from erp_core.metadata.compiler import CompiledField, invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

PARENT = "t28.Order"
CHILD = "t28.OrderLine"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"res28api-{tag}-{user_id.hex}@test.example"
    slug = f"r28api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res28 API {tag}",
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


@pytest_asyncio.fixture
async def timeline_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch entities, two tenants, permlevel-hidden custom notes."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop", ["Tenant Admin"])
    seller_id = uuid.uuid4()
    await create_identity_user(admin, seller_id, f"res28api-seller-{seller_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        seller_id,
        member["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Sales User')",
        uuid.uuid4(),
        member["tenant_id"],
    )
    seller_role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Sales User'",
        member["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        member["tenant_id"],
        seller_id,
        seller_role_id,
    )
    outsider = await _make_member(admin, "stranger", ["Tenant Admin"])
    # Clean slate first: a failed setup skips teardown (it runs only after
    # yield), so partial tables/catalog rows from an aborted run are dropped
    # here rather than leaking into the next test.
    await admin.execute("DROP TABLE IF EXISTS t28.order_line")
    await admin.execute("DROP TABLE IF EXISTS t28.shop_order")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", PARENT, CHILD)
    await admin.execute("DELETE FROM meta.field WHERE entity_key IN ($1, $2)", PARENT, CHILD)
    await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", PARENT, CHILD)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t28")
    await create_entity_table(admin, "t28", "shop_order")
    await admin.execute("ALTER TABLE t28.shop_order ADD COLUMN title text")
    await create_entity_table(admin, "t28", "order_line", parent="shop_order")
    await admin.execute(
        "ALTER TABLE t28.order_line ADD COLUMN item_code text,"
        " ADD COLUMN qty integer NOT NULL DEFAULT 1"
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't28', 't28.shop_order', 'Order', TRUE,"
        " $2::jsonb, $3::jsonb)",
        PARENT,
        json.dumps({"series": "T28-ORD-.#####"}),
        json.dumps(
            {
                "entity": "Order",
                "fields": [
                    {"name": "title", "type": "data"},
                    {"name": "notes", "type": "text", "storage": "custom"},
                    {"name": "lines", "type": "table", "target": CHILD},
                ],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_child, definition)"
        " VALUES ($1, 't28', 't28.order_line', 'Order Line', TRUE, $2::jsonb)",
        CHILD,
        json.dumps(
            {
                "entity": "OrderLine",
                "fields": [
                    {"name": "item_code", "type": "data", "required": True},
                    {"name": "qty", "type": "int"},
                ],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't28', 'data', 'Title', 'column'),"
        " ($1, 'notes', 't28', 'text', 'Notes', 'custom'),"
        " ($1, 'lines', 't28', 'table', 'Lines', 'virtual')",
        PARENT,
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'item_code', 't28', 'data', 'Item', 'column'),"
        " ($1, 'qty', 't28', 'int', 'Qty', 'column')",
        CHILD,
    )
    # Notes live above permlevel 0: Tenant Admin holds a level-1 grant and
    # sees them, Sales User does not.
    await admin.execute(
        "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'notes'",
        PARENT,
    )
    for entity_key in (PARENT, CHILD):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Tenant Admin', 0, 't28', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
            entity_key,
        )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, 'Tenant Admin', 1, 't28', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
        PARENT,
    )
    for entity_key in (PARENT, CHILD):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Sales User', 0, 't28', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)",
            entity_key,
        )
    invalidate_all_cached()
    try:
        yield {
            "member": member,
            "seller_id": seller_id,
            "outsider": outsider,
            "admin": admin,
        }
    finally:
        try:
            # The lifecycle trigger blocks hard deletes of submitted rows,
            # so teardown bypasses triggers (superuser connection,
            # tenant-scoped deletes only).
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tenant_id in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute(
                        "DELETE FROM t28.order_line WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute(
                        "DELETE FROM t28.shop_order WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute(
                        "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute(
                        "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
                    await admin.execute(
                        "DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
                for uid in (member["user_id"], seller_id, outsider["user_id"]):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tenant_id in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                for uid in (member["user_id"], seller_id, outsider["user_id"]):
                    await delete_identity_user(admin, uid)
                await admin.execute(
                    "DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", PARENT, CHILD
                )
                await admin.execute(
                    "DELETE FROM meta.field WHERE entity_key IN ($1, $2)", PARENT, CHILD
                )
                await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", PARENT, CHILD)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(member: dict[str, UUID], roles: tuple[str, ...]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _audit_rows(
    admin: asyncpg.Connection, tenant_id: UUID, entity: str, document_id: UUID
) -> list[asyncpg.Record]:
    rows: list[asyncpg.Record] = await admin.fetch(
        "SELECT action, diff FROM audit.change_log"
        " WHERE tenant_id = $1 AND entity = $2 AND document_id = $3"
        " ORDER BY created_at ASC, id ASC",
        tenant_id,
        entity,
        document_id,
    )
    return rows


async def _timeline(app: FastAPI, document_id: str, **params: Any) -> httpx.Response:
    return await _request(
        app, "GET", f"/api/v1/resource/{PARENT}/{document_id}/timeline", params=params
    )


async def test_create_update_child_write_one_row_each(timeline_seed: dict[str, Any]) -> None:
    """Create, update and a child-row write each produce exactly one row."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))

    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}",
        json={"title": "First", "lines": [{"item_code": "A", "qty": 2}]},
    )
    assert created.status_code == 201, created.text
    doc = created.json()

    rows = await _audit_rows(admin, tenant_id, "t28.shop_order", UUID(doc["id"]))
    assert [row["action"] for row in rows] == ["insert"]

    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{doc['id']}",
        json={"title": "Second", "version": doc["version"]},
    )
    assert patched.status_code == 200, patched.text

    rows = await _audit_rows(admin, tenant_id, "t28.shop_order", UUID(doc["id"]))
    assert [row["action"] for row in rows] == ["insert", "update"]

    child_id = await admin.fetchval(
        "SELECT id FROM t28.order_line WHERE tenant_id = $1 AND parent_id = $2",
        tenant_id,
        UUID(doc["id"]),
    )
    child_rows = await _audit_rows(admin, tenant_id, "t28.order_line", child_id)
    assert [row["action"] for row in child_rows] == ["insert"]

    timeline = await _timeline(app, doc["id"])
    assert timeline.status_code == 200, timeline.text
    items = timeline.json()["items"]
    assert [item["kind"] for item in items if "child" not in item] == ["updated", "created"]
    created_item = next(item for item in items if item["kind"] == "created" and "child" not in item)
    fields = {change["field"] for change in created_item["changes"]}
    assert "title" in fields
    assert not (fields & {"tenant_id", "modified_at", "modified_by", "version", "custom"})
    title_change = next(c for c in created_item["changes"] if c["field"] == "title")
    assert title_change["old"] is None
    assert title_change["new"] == "First"
    assert title_change["label"] == "Title"
    child_items = [item for item in items if "child" in item]
    assert len(child_items) == 1
    assert child_items[0]["child"]["entity"] == CHILD
    assert child_items[0]["child"]["field"] == "lines"
    update_item = next(item for item in items if item["kind"] == "updated")
    assert update_item["changes"] == [
        {"field": "title", "label": "Title", "old": "First", "new": "Second"}
    ]


async def test_noop_update_leaves_no_row(timeline_seed: dict[str, Any]) -> None:
    """A PATCH that changes nothing writes no audit row."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Same"})
    assert created.status_code == 201, created.text
    doc = created.json()

    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{doc['id']}",
        json={"title": "Same", "version": doc["version"]},
    )
    assert patched.status_code == 200, patched.text

    rows = await _audit_rows(admin, tenant_id, "t28.shop_order", UUID(doc["id"]))
    assert [row["action"] for row in rows] == ["insert"]


async def test_rolled_back_write_leaves_no_rows(timeline_seed: dict[str, Any]) -> None:
    """Audit rows live in the write's transaction: rollback erases them."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    user_id = timeline_seed["member"]["user_id"]

    audit_table(_SHOP_ORDER)  # an entity table (the compiler registers it on first use)
    try:
        async with admin.transaction():
            with audit_actor(user_id):
                await insert(
                    TenantConnection(admin, tenant_id),
                    _SHOP_ORDER,
                    {"name": "T28-ORD-ROLLBACK", "title": "Gone"},
                )
            inside = await admin.fetchval(
                "SELECT count(*) FROM audit.change_log"
                " WHERE tenant_id = $1 AND entity = 't28.shop_order'",
                tenant_id,
            )
            assert inside == 1
            raise _Rollback
    except _Rollback:
        pass

    remaining = await admin.fetchval(
        "SELECT count(*) FROM audit.change_log WHERE tenant_id = $1 AND entity = 't28.shop_order'",
        tenant_id,
    )
    assert remaining == 0


class _Rollback(Exception):
    pass


_SHOP_ORDER = Table("t28.shop_order", columns=("name", "title"), register=False)


async def test_submit_cancel_amend_kinds(timeline_seed: dict[str, Any]) -> None:
    """Lifecycle transitions surface as submitted/cancelled/amended, one row each."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Lifecycle"})
    doc = created.json()

    submitted = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    rows = await _audit_rows(admin, tenant_id, "t28.shop_order", UUID(doc["id"]))
    assert [row["action"] for row in rows] == ["insert", "update"]
    timeline = (await _timeline(app, doc["id"])).json()["items"]
    assert timeline[0]["kind"] == "submitted"
    assert timeline[0]["action"] == "update"

    cancelled = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{doc['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    rows = await _audit_rows(admin, tenant_id, "t28.shop_order", UUID(doc["id"]))
    assert [row["action"] for row in rows] == ["insert", "update", "update"]
    timeline = (await _timeline(app, doc["id"])).json()["items"]
    assert timeline[0]["kind"] == "cancelled"

    amended = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{doc['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code == 200, amended.text
    amended_doc = amended.json()
    amended_rows = await _audit_rows(admin, tenant_id, "t28.shop_order", UUID(amended_doc["id"]))
    assert [row["action"] for row in amended_rows] == ["insert"]
    amended_timeline = (await _timeline(app, amended_doc["id"])).json()["items"]
    assert amended_timeline[-1]["kind"] == "amended"


async def test_delete_draft_hard_deletes(timeline_seed: dict[str, Any]) -> None:
    """Deleting a draft answers 204, keeps one delete row, hides the timeline."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Doomed"})
    doc = created.json()

    deleted = await _request(
        app,
        "DELETE",
        f"/api/v1/resource/{PARENT}/{doc['id']}",
        json={"version": doc["version"]},
    )
    assert deleted.status_code == 204, deleted.text
    rows = await _audit_rows(admin, tenant_id, "t28.shop_order", UUID(doc["id"]))
    assert [row["action"] for row in rows] == ["insert", "delete"]

    timeline = await _timeline(app, doc["id"])
    assert timeline.status_code == 404


async def test_hidden_changes_omitted_for_seller(timeline_seed: dict[str, Any]) -> None:
    """Permlevel-hidden fields vanish from changes; fully-hidden updates vanish."""
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))
    seller_app = _app_for(
        {"tenant_id": tenant_id, "user_id": timeline_seed["seller_id"]}, ("Sales User",)
    )

    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}",
        json={"title": "Secret", "notes": "classified"},
    )
    assert created.status_code == 201, created.text
    doc = created.json()

    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{doc['id']}",
        json={"notes": "reclassified", "version": doc["version"]},
    )
    assert patched.status_code == 200, patched.text

    admin_items = (await _timeline(app, doc["id"])).json()["items"]
    admin_update = next(item for item in admin_items if item["kind"] == "updated")
    assert admin_update["changes"] == [
        {"field": "notes", "label": "Notes", "old": "classified", "new": "reclassified"}
    ]
    admin_created = next(item for item in admin_items if item["kind"] == "created")
    assert any(
        change["field"] == "notes" and change["new"] == "classified"
        for change in admin_created["changes"]
    )

    seller_items = (await _timeline(seller_app, doc["id"])).json()["items"]
    assert [item["kind"] for item in seller_items] == ["created"]
    seller_created = seller_items[0]
    assert all(change["field"] != "notes" for change in seller_created["changes"])


async def test_sudo_visible_only_to_admin(timeline_seed: dict[str, Any]) -> None:
    """System (sudo) entries are visible only to the Tenant Admin role."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))
    seller_app = _app_for(
        {"tenant_id": tenant_id, "user_id": timeline_seed["seller_id"]}, ("Sales User",)
    )

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Escalated"})
    doc = created.json()
    await admin.execute(
        "INSERT INTO audit.change_log (tenant_id, entity, document_id, action, diff, actor)"
        " VALUES ($1, $2, $3, 'sudo', $4::jsonb, $5)",
        tenant_id,
        "t28.shop_order",
        UUID(doc["id"]),
        json.dumps({"reason": "break-glass fix"}),
        timeline_seed["member"]["user_id"],
    )

    admin_items = (await _timeline(app, doc["id"])).json()["items"]
    system_items = [item for item in admin_items if item["kind"] == "system"]
    assert len(system_items) == 1
    assert system_items[0]["action"] == "sudo"
    assert system_items[0]["changes"] == []

    seller_items = (await _timeline(seller_app, doc["id"])).json()["items"]
    assert all(item["kind"] != "system" for item in seller_items)


async def test_other_tenant_timeline_is_404(timeline_seed: dict[str, Any]) -> None:
    """Another tenant sees 404 and never the rows (tenant isolation)."""
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))
    stranger_app = _app_for(timeline_seed["outsider"], ("Tenant Admin",))

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Private"})
    doc = created.json()

    assert (await _timeline(stranger_app, doc["id"])).status_code == 404

    # A role without any read grant is 403, not 404.
    norole_app = _app_for(timeline_seed["member"], ("Visitor",))
    assert (await _timeline(norole_app, doc["id"])).status_code == 403


async def test_record_rule_hides_document_timeline(timeline_seed: dict[str, Any]) -> None:
    """A record rule that hides the row turns the timeline 404 for the role."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))
    seller_app = _app_for(
        {"tenant_id": tenant_id, "user_id": timeline_seed["seller_id"]}, ("Sales User",)
    )

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Hidden Co"})
    assert created.status_code == 201, created.text
    doc = created.json()

    await admin.execute(
        "INSERT INTO meta.record_rule"
        " (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, '__test__', $2, $3, $4::jsonb, TRUE)",
        PARENT,
        ["Sales User"],
        ["read", "write"],
        json.dumps({"field": "title", "op": "!=", "value": "Hidden Co"}),
    )
    invalidate_all_cached()
    try:
        assert (await _timeline(app, doc["id"])).status_code == 200
        assert (await _timeline(seller_app, doc["id"])).status_code == 404
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", PARENT)
        invalidate_all_cached()


async def test_timeline_pagination(timeline_seed: dict[str, Any]) -> None:
    """Keyset pagination walks newest-first without overlap or gaps."""
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "v1"})
    doc = created.json()
    version = doc["version"]
    for title in ("v2", "v3"):
        patched = await _request(
            app,
            "PATCH",
            f"/api/v1/resource/{PARENT}/{doc['id']}",
            json={"title": title, "version": version},
        )
        assert patched.status_code == 200, patched.text
        version = patched.json()["version"]

    first = (await _timeline(app, doc["id"], limit=1)).json()
    assert len(first["items"]) == 1
    assert first["next_cursor"] is not None

    second = (await _timeline(app, doc["id"], limit=1, cursor=first["next_cursor"])).json()
    assert len(second["items"]) == 1
    assert second["items"][0]["id"] != first["items"][0]["id"]

    third = (await _timeline(app, doc["id"], limit=1, cursor=second["next_cursor"])).json()
    assert len(third["items"]) == 1
    assert third["next_cursor"] is None

    seen = {first["items"][0]["id"], second["items"][0]["id"], third["items"][0]["id"]}
    assert len(seen) == 3

    bad = await _timeline(app, doc["id"], cursor="not-a-cursor")
    assert bad.status_code == 400


async def test_history_leaves_out_bookkeeping_but_keeps_the_events(
    timeline_seed: dict[str, Any],
) -> None:
    """No ids, owners or empty values (issue #414).

    Submitting still shows although only the document status changed.
    """
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}",
        json={
            "title": "Desk",
            "lines": [
                {"item_code": "OAK", "qty": 2},
                # A record id in a field that is no link: nobody can read it.
                {"item_code": str(uuid.uuid4()), "qty": 3},
            ],
        },
    )
    doc = created.json()
    submitted = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )
    assert submitted.status_code == 200

    items = (await _timeline(app, doc["id"])).json()["items"]

    [creation] = [item for item in items if item["kind"] == "created" and "child" not in item]
    assert {change["label"] for change in creation["changes"]} == {"Name", "Title"}
    rows = [item["changes"] for item in items if "child" in item]
    shown = [{(change["label"], change["new"]) for change in changes} for changes in rows]
    assert sorted(shown, key=len) == [{("Qty", 3)}, {("Item", "OAK"), ("Qty", 2)}]
    [submission] = [item for item in items if item["kind"] == "submitted"]
    assert submission["changes"] == []


def test_history_keeps_linked_records() -> None:
    """The client shows the title of a link; other ids mean nothing to anybody."""
    fields = {
        name: CompiledField(
            name=name, type=kind, label=name.title(), storage="column", module="t28"
        )
        for name, kind in (("item", "link"), ("order_line", "data"))
    }
    item = str(uuid.uuid4())
    changes = _change_entries(
        "insert",
        {"item": item, "order_line": str(uuid.uuid4())},
        readable=set(fields),
        fields=fields,
    )
    assert changes == [{"field": "item", "label": "Item", "old": None, "new": item}]


def test_history_names_only_the_custom_fields_that_changed() -> None:
    fields = {
        name: CompiledField(name=name, type=kind, label=name, storage="custom", module="tenant")
        for name, kind in (("vip", "check"), ("note", "data"), ("size", "data"))
    }
    old = {"vip": True, "note": "a", "size": "L"}
    changes = _change_entries(
        "update",
        {"custom": {"old": old, "new": {**old, "note": "b"}}},
        readable=set(fields),
        fields=fields,
    )
    assert changes == [{"field": "note", "label": "note", "old": "a", "new": "b"}]


async def test_rows_route_to_month_partition_and_default(
    timeline_seed: dict[str, Any],
) -> None:
    """Live rows land in the current-month partition; far-future rows default."""
    admin = timeline_seed["admin"]
    tenant_id = timeline_seed["member"]["tenant_id"]
    app = _app_for(timeline_seed["member"], ("Tenant Admin",))

    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Routed"})
    doc = created.json()
    current_partition = await admin.fetchval(
        "SELECT 'change_log_' || to_char(date_trunc('month', now()), 'YYYY_MM')"
    )
    assert (
        await admin.fetchval(
            "SELECT tableoid::regclass::text FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = $2 AND document_id = $3",
            tenant_id,
            "t28.shop_order",
            UUID(doc["id"]),
        )
    ) == f"audit.{current_partition}"

    await admin.execute(
        "INSERT INTO audit.change_log"
        " (tenant_id, entity, document_id, action, diff, created_at)"
        " VALUES ($1, $2, $3, 'insert', '{}', now() + interval '20 years')",
        tenant_id,
        "t28.shop_order",
        UUID(doc["id"]),
    )
    try:
        assert (
            await admin.fetchval(
                "SELECT tableoid::regclass::text FROM audit.change_log"
                " WHERE tenant_id = $1 AND created_at > now() + interval '19 years'",
                tenant_id,
            )
        ) == "audit.change_log_default"
    finally:
        await admin.execute(
            "DELETE FROM audit.change_log WHERE tenant_id = $1 AND created_at > now()",
            tenant_id,
        )
