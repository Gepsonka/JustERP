"""Child-table API tests (issue #24, ARCHITECTURE.md §6.2, §7.2, §27).

Runs against the shared local database with a per-test tenant; everything
seeded is dropped afterwards. A scratch ``t24.Order`` parent (one ``table``
field ``lines`` targeting the ``t24.OrderLine`` child) proves the
acceptance criterion: parent + children round trip with ordering preserved.
The suite also covers the diff-based PATCH save, the 400 on direct child
writes, lifecycle inheritance (submitted/cancelled parents reject child
writes; amend copies rows to the ``NAME-1`` draft), and child lists through
the query builder (filter/order/fields over the link columns).
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.resource import children, lifecycle
from erp_core.controllers import ControllerRegistry
from erp_core.data import insert
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

PARENT = "t24.Order"
CHILD = "t24.OrderLine"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"res24api-{tag}-{user_id.hex}@test.example"
    slug = f"r24api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res24 API {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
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
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def order_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch parent/child tables, catalog rows and one member tenant."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop")
    # Clean slate first: a failed setup skips teardown (it runs only after
    # yield), so partial tables/catalog rows from an aborted run are dropped
    # here rather than leaking into the next test. The deletes are explicit
    # instead of relying on FK cascades (teardown runs under replica role,
    # which suppresses cascade triggers).
    await admin.execute("DROP TABLE IF EXISTS t24.order_line")
    await admin.execute("DROP TABLE IF EXISTS t24.shop_order")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", PARENT, CHILD)
    await admin.execute("DELETE FROM meta.field WHERE entity_key IN ($1, $2)", PARENT, CHILD)
    await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", PARENT, CHILD)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t24")
    await create_entity_table(admin, "t24", "shop_order")
    await admin.execute("ALTER TABLE t24.shop_order ADD COLUMN title text")
    await create_entity_table(admin, "t24", "order_line", parent="shop_order")
    await admin.execute(
        "ALTER TABLE t24.order_line ADD COLUMN item_code text, ADD COLUMN note text,"
        " ADD COLUMN qty integer NOT NULL DEFAULT 1"
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't24', 't24.shop_order', 'Order', TRUE,"
        " $2::jsonb, $3::jsonb)",
        PARENT,
        json.dumps({"series": "T24-ORD-.#####"}),
        json.dumps(
            {
                "entity": "Order",
                "fields": [
                    {"name": "title", "type": "data"},
                    {"name": "lines", "type": "table", "target": CHILD},
                ],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_child, definition)"
        " VALUES ($1, 't24', 't24.order_line', 'Order Line', TRUE, $2::jsonb)",
        CHILD,
        json.dumps(
            {
                "entity": "OrderLine",
                "fields": [
                    {"name": "item_code", "type": "data", "required": True},
                    {"name": "qty", "type": "int"},
                    {"name": "note", "type": "data"},
                ],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't24', 'data', 'Title', 'column'),"
        " ($1, 'lines', 't24', 'table', 'Lines', 'virtual')",
        PARENT,
    )
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage, required)"
        " VALUES ($1, 'item_code', 't24', 'data', 'Item', 'column', TRUE),"
        " ($1, 'qty', 't24', 'int', 'Qty', 'column', FALSE),"
        " ($1, 'note', 't24', 'data', 'Note', 'column', FALSE)",
        CHILD,
    )
    for entity_key in (PARENT, CHILD):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Tenant Admin', 0, 't24', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
            entity_key,
        )
    invalidate_all_cached()
    try:
        yield {"member": member}
    finally:
        try:
            # The lifecycle trigger blocks hard deletes of submitted rows,
            # so teardown bypasses triggers (superuser connection,
            # tenant-scoped deletes only).
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                tenant_id = member["tenant_id"]
                await admin.execute("DELETE FROM t24.order_line WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM t24.shop_order WHERE tenant_id = $1", tenant_id)
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id
                )
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
                # Explicit deletes: replica role suppresses FK cascades.
                await admin.execute(
                    "DELETE FROM meta.permission WHERE entity_key IN ($1, $2)",
                    PARENT,
                    CHILD,
                )
                await admin.execute(
                    "DELETE FROM meta.field WHERE entity_key IN ($1, $2)", PARENT, CHILD
                )
                await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", PARENT, CHILD)
                await admin.execute("DROP TABLE t24.order_line")
                await admin.execute("DROP TABLE t24.shop_order")
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
                await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                await delete_identity_user(admin, member["user_id"])
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    """Drop the process-wide engine pool after each test (fresh event loop)."""
    yield
    await close_pool()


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


def _lines() -> list[dict[str, Any]]:
    return [
        {"item_code": "WIDGET", "qty": 2},
        {"item_code": "GADGET", "qty": 1},
        {"item_code": "SPRING", "qty": 5},
    ]


async def _create_order(app: FastAPI, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"title": "Shop order", "lines": _lines(), **extra}
    created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json=body)
    assert created.status_code == 201, created.text
    document: dict[str, Any] = created.json()
    return document


async def _move(app: FastAPI, document: dict[str, Any], action: str) -> dict[str, Any]:
    """Run one lifecycle action on ``document`` and return the result."""
    url = f"/api/v1/resource/{PARENT}/{document['id']}/actions/{action}"
    moved = await _request(app, "POST", url, json={"version": document["version"]})
    assert moved.status_code == 200, moved.text
    result: dict[str, Any] = moved.json()
    return result


def _win_after_load(
    monkeypatch: pytest.MonkeyPatch, action: str, winner: Callable[[], Awaitable[None]]
) -> None:
    """Run ``winner`` between the load and the writes of the next ``action``."""
    original = lifecycle._load_for_action

    async def racing(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        if kwargs["action"] == action:
            await winner()
        return result

    monkeypatch.setattr(lifecycle, "_load_for_action", racing)


async def test_null_clears_a_cell_or_names_the_one_that_needs_a_value(
    order_seed: dict[str, Any],
) -> None:
    """On create and update alike; ``note`` may be empty, the others not."""
    app = _app_for(order_seed["member"])
    document = await _create_order(
        app,
        lines=[
            {"item_code": "A", "qty": 1, "note": None},
            {"item_code": "B", "qty": 2, "note": "x"},
        ],
    )
    first, second = document["lines"]
    assert (first["note"], second["note"]) == (None, "x")

    url = f"/api/v1/resource/{PARENT}/{document['id']}"
    rows = [first, {**second, "note": None}, {"item_code": "C", "qty": 3, "note": None}]
    saved = await _request(app, "PATCH", url, json={"version": document["version"], "lines": rows})
    assert saved.status_code == 200, saved.text
    assert [row["note"] for row in saved.json()["lines"]] == [None, None, None]

    empty = {"item_code": None, "qty": None}
    for method, path, body in (
        ("POST", f"/api/v1/resource/{PARENT}", {"title": "T", "lines": [empty]}),
        ("PATCH", url, {"version": saved.json()["version"], "lines": [{**first, **empty}]}),
    ):
        refused = await _request(app, method, path, json=body)
        assert refused.status_code == 400, refused.text
        assert [(entry["field"], entry["code"]) for entry in refused.json()["errors"]] == [
            ("lines[0].item_code", "required"),
            ("lines[0].qty", "required"),
        ]


async def test_parent_children_round_trip_with_ordering(
    order_seed: dict[str, Any],
) -> None:
    """Acceptance criterion: create → read → reorder keeps ``idx`` order."""
    app = _app_for(order_seed["member"])

    document = await _create_order(app)
    rows = document["lines"]
    assert [row["item_code"] for row in rows] == ["WIDGET", "GADGET", "SPRING"]
    assert [row["idx"] for row in rows] == [0, 1, 2]
    assert all(row["parent_field"] == "lines" for row in rows)
    assert all(row["parent_id"] == document["id"] for row in rows)
    version = document["version"]

    reread = await _request(app, "GET", f"/api/v1/resource/{PARENT}/{document['id']}")
    assert reread.status_code == 200
    assert [row["item_code"] for row in reread.json()["lines"]] == [
        "WIDGET",
        "GADGET",
        "SPRING",
    ]

    # Reorder by resending the same rows (with ids) in the new order.
    reordered = [rows[2], rows[0], rows[1]]
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{document['id']}",
        json={"version": version, "lines": reordered},
    )
    assert patched.status_code == 200, patched.text
    moved = patched.json()["lines"]
    assert [row["item_code"] for row in moved] == ["SPRING", "WIDGET", "GADGET"]
    assert [row["idx"] for row in moved] == [0, 1, 2]
    # Reordering keeps row identities: no row is deleted and reinserted.
    assert {row["id"] for row in moved} == {row["id"] for row in rows}

    reread = await _request(app, "GET", f"/api/v1/resource/{PARENT}/{document['id']}")
    assert [row["item_code"] for row in reread.json()["lines"]] == [
        "SPRING",
        "WIDGET",
        "GADGET",
    ]


async def test_before_insert_sees_the_new_rows_but_cannot_change_them(
    order_seed: dict[str, Any],
) -> None:
    """They are validated by then, so a change would be stored unchecked (issue #456)."""
    seen: list[Any] = []

    async def meddle(doc: Any, ctx: Any) -> None:
        rows = ctx.new_rows["lines"]
        with pytest.raises(TypeError):
            rows[0]["qty"] = 7
        seen.extend((row["item_code"], row["qty"]) for row in rows)

    hooks = HookRegistry()
    hooks.register(PARENT, "before_insert", meddle)
    hooks.freeze(module_order=["core"])
    app = _app_for(order_seed["member"])
    app.state.engine_registries = EngineRegistries(
        controllers=ControllerRegistry(), hooks=hooks, order=("core",), dependencies={"core": ()}
    )

    created = await _create_order(app)

    assert seen == [("WIDGET", 2), ("GADGET", 1), ("SPRING", 5)]
    assert [line["qty"] for line in created["lines"]] == [2, 1, 5]


async def test_patch_diff_updates_inserts_and_deletes_rows(
    order_seed: dict[str, Any],
) -> None:
    app = _app_for(order_seed["member"])

    document = await _create_order(app)
    rows = document["lines"]

    changed = dict(rows[0])
    changed["qty"] = 9
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{document['id']}",
        json={
            "version": document["version"],
            # Keep row 0 (edited), drop row 1, keep row 2, append a new row.
            "lines": [changed, rows[2], {"item_code": "BOLT", "qty": 7}],
        },
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()["lines"]
    assert [(row["item_code"], row["qty"]) for row in updated] == [
        ("WIDGET", 9),
        ("SPRING", 5),
        ("BOLT", 7),
    ]
    assert [row["idx"] for row in updated] == [0, 1, 2]
    assert updated[0]["id"] == rows[0]["id"]
    assert updated[1]["id"] == rows[2]["id"]

    reread = await _request(app, "GET", f"/api/v1/resource/{PARENT}/{document['id']}")
    assert len(reread.json()["lines"]) == 3


async def test_patch_only_child_rows_without_parent_changes(
    order_seed: dict[str, Any],
) -> None:
    """A PATCH carrying only ``lines`` is a real change, not an empty PATCH."""
    app = _app_for(order_seed["member"])

    document = await _create_order(app)
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{document['id']}",
        json={"version": document["version"], "lines": []},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["lines"] == []


async def test_unknown_child_row_id_is_400(order_seed: dict[str, Any]) -> None:
    app = _app_for(order_seed["member"])

    document = await _create_order(app)
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{document['id']}",
        json={
            "version": document["version"],
            "lines": [{"id": str(uuid.uuid4()), "item_code": "GHOST", "qty": 1}],
        },
    )
    assert patched.status_code == 400
    assert patched.json()["type"] == "validation_error"


async def test_new_child_rows_must_not_carry_ids(order_seed: dict[str, Any]) -> None:
    app = _app_for(order_seed["member"])

    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}",
        json={"title": "Bad ids", "lines": [{"id": str(uuid.uuid4()), "item_code": "X"}]},
    )
    assert created.status_code == 400


async def test_direct_child_writes_are_400(order_seed: dict[str, Any]) -> None:
    """Child rows are managed through the parent: no direct POST/PATCH."""
    app = _app_for(order_seed["member"])

    created = await _request(
        app, "POST", f"/api/v1/resource/{CHILD}", json={"item_code": "X", "qty": 1}
    )
    assert created.status_code == 400
    assert created.json()["type"] == "validation_error"

    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{CHILD}/{uuid.uuid4()}",
        json={"version": 1, "qty": 2},
    )
    assert patched.status_code == 400

    submit = await _request(
        app,
        "POST",
        f"/api/v1/resource/{CHILD}/{uuid.uuid4()}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 400


async def test_child_rows_are_reportable_through_the_query_builder(
    order_seed: dict[str, Any],
) -> None:
    app = _app_for(order_seed["member"])
    first = await _create_order(app)
    second = await _create_order(app)

    listed = await _request(app, "GET", f"/api/v1/resource/{CHILD}")
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["items"]) == 6

    scoped = await _request(
        app,
        "GET",
        f"/api/v1/resource/{CHILD}",
        params={
            "filters": json.dumps({"field": "parent_id", "op": "=", "value": first["id"]}),
            "order_by": "idx",
            "fields": "item_code,qty,idx",
        },
    )
    assert scoped.status_code == 200, scoped.text
    items = scoped.json()["items"]
    assert [item["item_code"] for item in items] == ["WIDGET", "GADGET", "SPRING"]
    assert set(items[0]) == {"id", "item_code", "qty", "idx"}

    other = await _request(
        app,
        "GET",
        f"/api/v1/resource/{CHILD}",
        params={
            "filters": json.dumps({"field": "parent_id", "op": "=", "value": second["id"]}),
            "order_by": "-idx",
        },
    )
    assert [item["item_code"] for item in other.json()["items"]] == [
        "SPRING",
        "GADGET",
        "WIDGET",
    ]


async def test_child_writes_follow_parent_lifecycle(order_seed: dict[str, Any]) -> None:
    """Submitted/cancelled parents reject child writes like parent PATCH."""
    app = _app_for(order_seed["member"])

    document = await _create_order(app)
    document_id = document["id"]

    submitted = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{document_id}/actions/submit",
        json={"version": document["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    submitted_doc = submitted.json()

    rejected = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{document_id}",
        json={"version": submitted_doc["version"], "lines": []},
    )
    assert rejected.status_code == 400

    cancelled = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{document_id}/actions/cancel",
        json={"version": submitted_doc["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    cancelled_doc = cancelled.json()

    rejected = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{document_id}",
        json={"version": cancelled_doc["version"], "lines": []},
    )
    assert rejected.status_code == 400


async def test_amend_copies_child_rows_to_the_draft(order_seed: dict[str, Any]) -> None:
    """Amend duplicates the document: the ``NAME-1`` draft owns its rows."""
    app = _app_for(order_seed["member"])

    document = await _create_order(app)
    document_id = document["id"]
    submitted = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{document_id}/actions/submit",
        json={"version": document["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    cancelled = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{document_id}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text

    amended = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{document_id}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code == 200, amended.text
    draft = amended.json()
    assert draft["name"] == f"{document['name']}-1"
    assert draft["docstatus"] == 0
    assert [row["item_code"] for row in draft["lines"]] == ["WIDGET", "GADGET", "SPRING"]
    assert [row["idx"] for row in draft["lines"]] == [0, 1, 2]
    # Fresh row identities under the new parent: editing the draft never
    # touches the cancelled original's rows.
    assert {row["id"] for row in draft["lines"]}.isdisjoint(
        {row["id"] for row in document["lines"]}
    )
    assert all(row["parent_id"] == draft["id"] for row in draft["lines"])

    # The cancelled original keeps its rows untouched.
    reread = await _request(app, "GET", f"/api/v1/resource/{PARENT}/{document_id}")
    assert [row["item_code"] for row in reread.json()["lines"]] == [
        "WIDGET",
        "GADGET",
        "SPRING",
    ]

    # The draft's rows are editable again.
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{draft['id']}",
        json={"version": draft["version"], "lines": []},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["lines"] == []


async def test_hard_delete_removes_child_rows(order_seed: dict[str, Any]) -> None:
    app = _app_for(order_seed["member"])

    document = await _create_order(app)
    deleted = await _request(
        app,
        "DELETE",
        f"/api/v1/resource/{PARENT}/{document['id']}",
        json={"version": document["version"]},
    )
    assert deleted.status_code == 204, deleted.text

    listed = await _request(app, "GET", f"/api/v1/resource/{CHILD}")
    assert listed.json()["items"] == []


async def test_delete_losing_to_a_submit_is_409(
    order_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A submit between a delete's load and its child deletes wins (#404)."""
    app = _app_for(order_seed["member"])
    document = await _create_order(app)
    url = f"/api/v1/resource/{PARENT}/{document['id']}"

    async def submit() -> None:
        await _move(app, document, "submit")

    _win_after_load(monkeypatch, "delete", submit)
    response = await _request(app, "DELETE", url, json={"version": document["version"]})

    assert response.status_code == 409, response.text
    assert response.json()["details"]["current_version"] == document["version"] + 1
    reread = await _request(app, "GET", url)
    assert reread.json()["docstatus"] == 1, reread.text
    assert len(reread.json()["lines"]) == len(document["lines"]), reread.text


async def test_amend_losing_to_a_delete_creates_nothing(
    order_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source deleted between an amend's load and its copy is not amended."""
    app = _app_for(order_seed["member"])
    document = await _create_order(app)
    cancelled = await _move(app, await _move(app, document, "submit"), "cancel")
    url = f"/api/v1/resource/{PARENT}/{document['id']}"

    async def delete() -> None:
        deleted = await _request(app, "DELETE", url, json={"version": cancelled["version"]})
        assert deleted.status_code == 200, deleted.text

    _win_after_load(monkeypatch, "amend", delete)
    response = await _request(
        app, "POST", f"{url}/actions/amend", json={"version": cancelled["version"]}
    )

    assert response.status_code == 404, response.text
    listed = await _request(app, "GET", f"/api/v1/resource/{PARENT}")
    assert listed.json()["items"] == [], listed.text


async def _until_queued_or_done(admin: asyncpg.Connection, request: asyncio.Task[Any]) -> None:
    """Wait until ``request`` queues on a database lock, or ends without one."""
    waiting = (
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(10):
        # Polled: a backend queuing on a lock raises no event to await.
        while not request.done() and not await admin.fetchval(waiting):  # noqa: ASYNC110
            await asyncio.sleep(0.02)


async def test_a_second_amend_waits_for_the_first(
    order_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two amends at once queue on the source: ``NAME-1``, then ``NAME-2``."""
    app = _app_for(order_seed["member"])
    document = await _create_order(app)
    cancelled = await _move(app, await _move(app, document, "submit"), "cancel")
    amend_url = f"/api/v1/resource/{PARENT}/{document['id']}/actions/amend"
    second: asyncio.Task[httpx.Response] | None = None
    admin = await asyncpg.connect(ADMIN_DSN)

    async def holding(*args: Any) -> Any:
        """Start the second amend once the first has picked its name."""
        nonlocal second
        if second is None:
            second = asyncio.create_task(
                _request(app, "POST", amend_url, json={"version": cancelled["version"]})
            )
            await _until_queued_or_done(admin, second)
        return await insert(*args)

    monkeypatch.setattr(lifecycle, "insert", holding)
    try:
        first = await _request(app, "POST", amend_url, json={"version": cancelled["version"]})
        assert second is not None
        later = await second
    finally:
        await admin.close()

    assert first.status_code == 200, first.text
    assert later.status_code == 200, later.text
    assert [first.json()["name"], later.json()["name"]] == [
        f"{document['name']}-1",
        f"{document['name']}-2",
    ]


async def test_a_draft_whose_row_is_linked_is_409(order_seed: dict[str, Any]) -> None:
    """A hand-written foreign key at a child row refuses the delete like any other link."""
    app = _app_for(order_seed["member"])
    document = await _create_order(app)
    url = f"/api/v1/resource/{PARENT}/{document['id']}"
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute("CREATE TABLE t24.line_note (line uuid REFERENCES t24.order_line (id))")
        try:
            line_id = document["lines"][0]["id"]
            await admin.execute("INSERT INTO t24.line_note VALUES ($1)", line_id)
            refused = await _request(app, "DELETE", url, json={"version": document["version"]})
        finally:
            await admin.execute("DROP TABLE t24.line_note")
    finally:
        await admin.close()
    assert refused.status_code == 409, refused.text
    assert "other records still link to it" in refused.json()["detail"]
    kept = await _request(app, "GET", url)
    assert len(kept.json()["lines"]) == len(document["lines"]), kept.text


async def test_a_delete_blocks_new_links_from_the_start(
    order_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row about to go takes no new link: whoever adds one waits, then is refused.

    With a weaker lock both could hold their part and deadlock on the rest.
    """
    app = _app_for(order_seed["member"])
    document = await _create_order(app)
    original = children._delete_child_rows
    admin = await asyncpg.connect(ADMIN_DSN)
    blocked: list[bool] = []

    async def probing(*args: Any, **kwargs: Any) -> None:
        try:
            await admin.fetch(
                "SELECT 1 FROM t24.shop_order WHERE id = $1 FOR KEY SHARE NOWAIT", document["id"]
            )
            blocked.append(False)
        except asyncpg.LockNotAvailableError:
            blocked.append(True)
        await original(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "_delete_child_rows", probing)
    try:
        deleted = await _request(
            app,
            "DELETE",
            f"/api/v1/resource/{PARENT}/{document['id']}",
            json={"version": document["version"]},
        )
    finally:
        await admin.close()
    assert deleted.status_code == 204, deleted.text
    assert blocked == [True]
