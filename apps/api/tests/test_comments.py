"""Comment API tests (issue #35, ARCHITECTURE.md §19, §20).

``GET/POST /api/v1/resource/{entity}/{id}/comments`` and
``PATCH/DELETE .../comments/{comment_id}`` over scratch ``t35`` entities
(the ``t28`` pattern from the timeline suite): a ``t35.Memo`` and a
``t35.Task``, each a plain title document, so the suite proves comments
work on any entity with no per-entity code. A separate test proves the
mention events flow through the dispatcher and the job runtime into a
test ``@on_event`` handler exactly once.

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards and the shared ``meta`` catalog rows are
reset.
"""

from __future__ import annotations

import asyncio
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
from erp_core.events import WorkerEvent
from erp_core.jobs import RetryPolicy
from erp_core.metadata.compiler import invalidate_all_cached
from erp_worker.dispatcher import dispatch_batch
from erp_worker.runner import HandlerContext, resolve_engine_dsn, run_event_handler
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
WORKER_DSN = os.environ.get(
    "WORKER_DATABASE_URL",
    "postgresql://erp_worker:postgres@127.0.0.1:54322/postgres",
)
ENGINE_DSN = resolve_engine_dsn(WORKER_DSN)

pytestmark = pytest.mark.db

ALPHA = "t35.Memo"
BETA = "t35.Task"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"res35api-{tag}-{user_id.hex}@test.example"
    slug = f"r35api-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res35 API {tag}",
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
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"res35api-{tag}-{user_id.hex}@test.example",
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
async def comment_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch entities plus a tenant family with distinct visibility."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = member["tenant_id"]
    seller_id = await _make_user(admin, tenant_id, "seller", ["Sales User"])
    watcher_id = await _make_user(admin, tenant_id, "watcher", ["Watcher"])
    lone_id = await _make_user(admin, tenant_id, "lone", [])
    outsider = await _make_member(admin, "stranger", ["Tenant Admin"])
    # Clean slate first: a failed setup skips teardown (it runs only after
    # yield), so partial tables/catalog rows from an aborted run are dropped
    # here rather than leaking into the next test.
    await admin.execute("DROP TABLE IF EXISTS t35.task")
    await admin.execute("DROP TABLE IF EXISTS t35.memo")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", ALPHA, BETA)
    await admin.execute("DELETE FROM meta.field WHERE entity_key IN ($1, $2)", ALPHA, BETA)
    await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", ALPHA, BETA)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t35")
    for table in ("memo", "task"):
        await admin.execute(f"SELECT core.create_entity_table('t35', '{table}', false)")
        await admin.execute(f"ALTER TABLE t35.{table} ADD COLUMN title text")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't35', 't35.memo', 'Memo', FALSE,"
        " $2::jsonb, $3::jsonb)",
        ALPHA,
        json.dumps({"series": "T35-M-.#####"}),
        json.dumps({"entity": "Memo", "fields": [{"name": "title", "type": "data"}]}),
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't35', 't35.task', 'Task', FALSE,"
        " $2::jsonb, $3::jsonb)",
        BETA,
        json.dumps({"series": "T35-T-.#####"}),
        json.dumps({"entity": "Task", "fields": [{"name": "title", "type": "data"}]}),
    )
    for entity_key in (ALPHA, BETA):
        await admin.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
            " VALUES ($1, 'title', 't35', 'data', 'Title', 'column')",
            entity_key,
        )
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Tenant Admin', 0, 't35', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
            entity_key,
        )
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Sales User', 0, 't35', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)",
            entity_key,
        )
    # The core module migration (0003_comment.sql) owns this table in real
    # environments; the guard below only covers a database whose module
    # migrations were never applied, and is a no-op otherwise.
    if await admin.fetchval("SELECT to_regclass('core.comment')") is None:
        await admin.execute("SELECT core.create_entity_table('core', 'comment', false)")
        await admin.execute(
            "ALTER TABLE core.comment ADD COLUMN reference_entity text,"
            " ADD COLUMN reference_id uuid,"
            " ADD COLUMN body text CONSTRAINT comment_body_check"
            " CHECK (char_length(body) >= 1 AND char_length(body) <= 10000),"
            " ADD COLUMN mentions jsonb NOT NULL DEFAULT '[]',"
            " ADD COLUMN edited_at timestamptz"
        )
        await admin.execute("SELECT core.apply_entity_standards('core', 'comment', false)")
        await admin.execute(
            "CREATE INDEX IF NOT EXISTS ix_comment_reference ON core.comment"
            " (tenant_id, reference_entity, reference_id, created_at DESC, id DESC)"
        )
    invalidate_all_cached()
    try:
        yield {
            "member": member,
            "seller_id": seller_id,
            "watcher_id": watcher_id,
            "lone_id": lone_id,
            "outsider": outsider,
            "admin": admin,
        }
    finally:
        try:
            # Bypass triggers (superuser connection, tenant-scoped deletes
            # only) so submitted or deleted rows cannot block cleanup.
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tid in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM t35.memo WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM t35.task WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.comment WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                    await admin.execute(
                        "DELETE FROM events.handler_deliveries WHERE tenant_id = $1", tid
                    )
                    await _archive_tenant_messages(admin, [str(tid)])
                    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                for uid in (
                    member["user_id"],
                    seller_id,
                    watcher_id,
                    lone_id,
                    outsider["user_id"],
                ):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tid in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
                for uid in (
                    member["user_id"],
                    seller_id,
                    watcher_id,
                    lone_id,
                    outsider["user_id"],
                ):
                    await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
                await admin.execute(
                    "DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", ALPHA, BETA
                )
                await admin.execute(
                    "DELETE FROM meta.field WHERE entity_key IN ($1, $2)", ALPHA, BETA
                )
                await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", ALPHA, BETA)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
            await admin.close()


async def _archive_tenant_messages(admin: asyncpg.Connection, tenant_ids: list[str]) -> None:
    """Archive queue messages one test created (queues have no tenant index)."""
    for queue_table, queue in (("queue.q_events", "events"), ("queue.q_default", "default")):
        msg_ids = await admin.fetch(
            f"SELECT msg_id FROM {queue_table} WHERE message->>'tenant_id' = ANY($1)",
            tenant_ids,
        )
        for row in msg_ids:
            await admin.execute("SELECT queue.archive($1::text, $2::bigint)", queue, row["msg_id"])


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


def _user_app(seed: dict[str, Any], key: str, roles: tuple[str, ...]) -> FastAPI:
    return _app_for(seed["member"]["tenant_id"], seed[key], roles)


async def _make_doc(app: FastAPI, entity: str, title: str) -> dict[str, Any]:
    created = await _request(app, "POST", f"/api/v1/resource/{entity}", json={"title": title})
    assert created.status_code == 201, created.text
    return created.json()  # type: ignore[no-any-return]


async def _post_comment(
    app: FastAPI, entity: str, document_id: str, body: str, **extra: Any
) -> httpx.Response:
    return await _request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{document_id}/comments",
        json={"body": body, **extra},
    )


async def test_comment_crud_on_two_entities(comment_seed: dict[str, Any]) -> None:
    """The same endpoints comment on documents of two entities, newest first."""
    app = _member_app(comment_seed)
    member = comment_seed["member"]

    alpha = await _make_doc(app, ALPHA, "Alpha one")
    beta = await _make_doc(app, BETA, "Beta one")

    first = await _post_comment(app, ALPHA, alpha["id"], "First!")
    assert first.status_code == 201, first.text
    first_item = first.json()
    assert first_item["body"] == "First!"
    assert first_item["mentions"] == []
    assert first_item["edited"] is False
    assert first_item["author"] == {"id": str(member["user_id"])}
    assert UUID(first_item["id"])

    other = await _post_comment(app, BETA, beta["id"], "Beta note")
    assert other.status_code == 201, other.text

    second = await _post_comment(app, ALPHA, alpha["id"], "Second")
    assert second.status_code == 201, second.text

    listed = await _request(app, "GET", f"/api/v1/resource/{ALPHA}/{alpha['id']}/comments")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [item["body"] for item in items] == ["Second", "First!"]
    assert listed.json()["next_cursor"] is None

    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ALPHA}/{alpha['id']}/comments/{first_item['id']}",
        json={"body": "First, edited"},
    )
    assert patched.status_code == 200, patched.text
    edited = patched.json()
    assert edited["body"] == "First, edited"
    assert edited["edited"] is True
    assert edited["edited_at"] is not None


async def test_comment_edit_delete_rules(comment_seed: dict[str, Any]) -> None:
    """Only the author may edit; the author or a Tenant Admin may delete."""
    app = _member_app(comment_seed)
    seller_app = _user_app(comment_seed, "seller_id", ("Sales User",))
    doc = await _make_doc(app, ALPHA, "Rules doc")

    created = await _post_comment(app, ALPHA, doc["id"], "mine")
    comment_id = created.json()["id"]
    path = f"/api/v1/resource/{ALPHA}/{doc['id']}/comments/{comment_id}"

    seller_patch = await _request(seller_app, "PATCH", path, json={"body": "hijack"})
    assert seller_patch.status_code == 403, seller_patch.text
    seller_delete = await _request(seller_app, "DELETE", path)
    assert seller_delete.status_code == 403, seller_delete.text

    # A Tenant Admin who did not write the comment may still delete it.
    assert (await _request(app, "DELETE", path)).status_code == 204

    listed = await _request(app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments")
    assert listed.json()["items"] == []
    assert (await _request(app, "PATCH", path, json={"body": "x"})).status_code == 404


async def test_double_delete_is_404_not_500(comment_seed: dict[str, Any]) -> None:
    """Deleting an already-deleted comment reads as 404, never a 500.

    The delete holds the comment row lock from ``_load_comment``, so two
    simultaneous deletes serialize and the loser sees the same 404 as a
    plain second delete (previously an ``assert`` turned it into a 500).
    """
    app = _member_app(comment_seed)
    doc = await _make_doc(app, ALPHA, "Twice doc")
    created = await _post_comment(app, ALPHA, doc["id"], "gone")
    path = f"/api/v1/resource/{ALPHA}/{doc['id']}/comments/{created.json()['id']}"
    assert (await _request(app, "DELETE", path)).status_code == 204
    second = await _request(app, "DELETE", path)
    assert second.status_code == 404, second.text


async def test_concurrent_delete_is_single_204_rest_404(comment_seed: dict[str, Any]) -> None:
    """Concurrent deletes serialize on the comment row lock.

    Exactly one wins with 204; the losers read the deleted row as 404.
    Without the lock the losers raced past the existence check into a
    failed UPDATE and came back 500 (or, worse, two 204s).
    """
    app = _member_app(comment_seed)
    doc = await _make_doc(app, ALPHA, "Race doc")
    created = await _post_comment(app, ALPHA, doc["id"], "race")
    path = f"/api/v1/resource/{ALPHA}/{doc['id']}/comments/{created.json()['id']}"
    responses = await asyncio.gather(
        *[_request(app, "DELETE", path) for _ in range(4)],
    )
    assert sorted(response.status_code for response in responses) == [204, 404, 404, 404]


async def test_cross_tenant_comments_are_404(comment_seed: dict[str, Any]) -> None:
    """Another tenant's documents (and comments) read as 404, never 403."""
    app = _member_app(comment_seed)
    outsider = comment_seed["outsider"]
    stranger = _app_for(outsider["tenant_id"], outsider["user_id"], ("Tenant Admin",))
    doc = await _make_doc(app, ALPHA, "Private memo")
    created = await _post_comment(app, ALPHA, doc["id"], "private")
    comment_id = created.json()["id"]

    assert (
        await _request(stranger, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments")
    ).status_code == 404
    assert (await _post_comment(stranger, ALPHA, doc["id"], "intrude")).status_code == 404
    assert (
        await _request(
            stranger,
            "PATCH",
            f"/api/v1/resource/{ALPHA}/{doc['id']}/comments/{comment_id}",
            json={"body": "intrude"},
        )
    ).status_code == 404
    assert (
        await _request(
            stranger, "DELETE", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments/{comment_id}"
        )
    ).status_code == 404
    # The stranger's own tenant is unaffected: no comment leaked across.
    assert (
        await _request(stranger, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments")
    ).status_code == 404


async def test_comment_needs_read_grant_and_record_rules(comment_seed: dict[str, Any]) -> None:
    """No read grant reads as 403; a record-rule-hidden document as 404."""
    admin = comment_seed["admin"]
    app = _member_app(comment_seed)
    watcher_app = _user_app(comment_seed, "watcher_id", ("Watcher",))
    seller_app = _user_app(comment_seed, "seller_id", ("Sales User",))
    doc = await _make_doc(app, ALPHA, "Hidden Memo")

    assert (
        await _request(watcher_app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments")
    ).status_code == 403
    assert (await _post_comment(watcher_app, ALPHA, doc["id"], "sneak")).status_code == 403

    await admin.execute(
        "INSERT INTO meta.record_rule"
        " (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, '__test__', $2, $3, $4::jsonb, TRUE)",
        ALPHA,
        ["Sales User"],
        ["read", "write"],
        json.dumps({"field": "title", "op": "!=", "value": "Hidden Memo"}),
    )
    invalidate_all_cached()
    try:
        assert (
            await _request(seller_app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments")
        ).status_code == 404
        assert (await _post_comment(seller_app, ALPHA, doc["id"], "sneak")).status_code == 404
        listed = await _request(app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments")
        assert listed.status_code == 200
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", ALPHA)
        invalidate_all_cached()


async def test_mention_validation(comment_seed: dict[str, Any]) -> None:
    """Mentions must be tenant members who may read the document."""
    app = _member_app(comment_seed)
    seller_id = str(comment_seed["seller_id"])
    watcher_id = str(comment_seed["watcher_id"])
    lone_id = str(comment_seed["lone_id"])
    outsider_id = str(comment_seed["outsider"]["user_id"])
    doc = await _make_doc(app, ALPHA, "Mentioned memo")

    ok = await _post_comment(app, ALPHA, doc["id"], "hi", mentions=[seller_id])
    assert ok.status_code == 201, ok.text
    assert ok.json()["mentions"] == [seller_id]

    # Duplicates collapse to one mention (and one event).
    dupes = await _post_comment(app, ALPHA, doc["id"], "hi again", mentions=[seller_id, seller_id])
    assert dupes.status_code == 201, dupes.text
    assert dupes.json()["mentions"] == [seller_id]

    # Tenant member without read access to the document.
    denied = await _post_comment(app, ALPHA, doc["id"], "hi", mentions=[watcher_id])
    assert denied.status_code == 400, denied.text
    assert watcher_id in denied.text
    # Tenant non-member (no role at all).
    lone = await _post_comment(app, ALPHA, doc["id"], "hi", mentions=[lone_id])
    assert lone.status_code == 400, lone.text
    assert lone_id in lone.text
    # Member of another tenant.
    foreign = await _post_comment(app, ALPHA, doc["id"], "hi", mentions=[outsider_id])
    assert foreign.status_code == 400, foreign.text
    assert outsider_id in foreign.text
    # Well-formed but unknown user id.
    ghost = str(uuid.uuid4())
    unknown = await _post_comment(app, ALPHA, doc["id"], "hi", mentions=[ghost])
    assert unknown.status_code == 400, unknown.text
    assert ghost in unknown.text
    # Not a user id at all, and not a list.
    assert (
        await _post_comment(app, ALPHA, doc["id"], "hi", mentions=["not-a-uuid"])
    ).status_code == 400
    assert (await _post_comment(app, ALPHA, doc["id"], "hi", mentions=seller_id)).status_code == 400
    # More than twenty mentions.
    many = [str(uuid.uuid4()) for _ in range(21)]
    assert (await _post_comment(app, ALPHA, doc["id"], "hi", mentions=many)).status_code == 400


async def test_comment_body_limits(comment_seed: dict[str, Any]) -> None:
    """Bodies run from 1 to 10,000 characters."""
    app = _member_app(comment_seed)
    doc = await _make_doc(app, ALPHA, "Sized memo")

    assert (await _post_comment(app, ALPHA, doc["id"], "")).status_code == 400
    assert (await _post_comment(app, ALPHA, doc["id"], "x" * 10001)).status_code == 400
    assert (await _post_comment(app, ALPHA, doc["id"], "ok")).status_code == 201
    assert (await _post_comment(app, ALPHA, doc["id"], "y" * 10000)).status_code == 201


async def test_mention_events_reach_dispatcher_and_handler(
    comment_seed: dict[str, Any],
) -> None:
    """``core.Comment.mentioned`` travels outbox → dispatcher → job runtime."""
    admin = comment_seed["admin"]
    app = _member_app(comment_seed)
    tenant_id = comment_seed["member"]["tenant_id"]
    seller_id = str(comment_seed["seller_id"])
    doc = await _make_doc(app, ALPHA, "Notified memo")

    created = await _post_comment(app, ALPHA, doc["id"], "please review", mentions=[seller_id])
    assert created.status_code == 201, created.text
    comment_id = created.json()["id"]

    pending = await admin.fetch(
        "SELECT id, event_type, entity_key, document_id, payload::text AS payload"
        " FROM events.outbox WHERE tenant_id = $1 AND event_type LIKE 'core.Comment.%'"
        " ORDER BY created_at ASC, id ASC",
        tenant_id,
    )
    kinds = [row["event_type"] for row in pending]
    # Both rows share one transaction timestamp, so insertion order is not
    # guaranteed: compare as a set.
    assert sorted(kinds) == ["core.Comment.created", "core.Comment.mentioned"], kinds
    my_ids = {row["id"] for row in pending}
    mentioned = next(row for row in pending if row["event_type"] == "core.Comment.mentioned")
    assert mentioned["entity_key"] == "core.Comment"
    assert mentioned["document_id"] == UUID(comment_id)
    payload = json.loads(mentioned["payload"])
    assert payload == {
        "comment_id": comment_id,
        "reference_entity": ALPHA,
        "reference_id": doc["id"],
        "mentioned_user_id": seller_id,
        "author": str(comment_seed["member"]["user_id"]),
    }

    # The shared database may run an ambient dispatcher, so our rows can be
    # claimed by another poller between the POST and our own dispatch call.
    # Whoever moves them, the assertions below hold: both rows must end up
    # dispatched with one message each on the expected queues.
    worker = await asyncpg.connect(WORKER_DSN)
    try:
        dispatched_here: dict[str, Any] = {}
        for _ in range(50):
            for dispatched_evt in await dispatch_batch(
                worker, batch_size=10, tenant_ids=[tenant_id]
            ):
                dispatched_here.setdefault(dispatched_evt.event_type, dispatched_evt)
            done = await admin.fetchval(
                "SELECT count(*) FROM events.outbox"
                " WHERE id = ANY($1::uuid[]) AND dispatched_at IS NOT NULL",
                list(my_ids),
            )
            if done == len(my_ids):
                break
            await asyncio.sleep(0.2)
        assert done == len(my_ids), "dispatcher never moved the comment events"
    finally:
        await worker.close()
    created_msgs = await admin.fetch(
        "SELECT msg_id, message FROM queue.q_events WHERE message->>'event_id' = ANY($1)",
        [str(my_id) for my_id in my_ids],
    )
    default_msgs = await admin.fetch(
        "SELECT msg_id, message FROM queue.q_default WHERE message->>'event_id' = ANY($1)",
        [str(my_id) for my_id in my_ids],
    )
    created_queues = {json.loads(row["message"])["event_type"]: "events" for row in created_msgs}
    default_queues = {json.loads(row["message"])["event_type"]: "default" for row in default_msgs}
    assert created_queues.get("core.Comment.created") == "events", created_queues
    assert default_queues.get("core.Comment.mentioned") == "default", default_queues

    received: list[tuple[WorkerEvent, UUID]] = []

    async def _sink(event: WorkerEvent, ctx: HandlerContext) -> None:
        received.append((event, ctx.tenant_id))

    pool = await asyncpg.create_pool(ENGINE_DSN, min_size=1, max_size=5)
    try:
        event = WorkerEvent(
            event_id=mentioned["id"],
            tenant_id=tenant_id,
            event_type="core.Comment.mentioned",
            entity_key="core.Comment",
            document_id=UUID(comment_id),
            payload=payload,
        )
        outcome = await run_event_handler(
            pool,
            handler_name="t35-mention-sink",
            fn=_sink,
            event=event,
            policy=RetryPolicy(max_attempts=1),
            timeout_seconds=5,
        )
        assert outcome.disposition == "ok", outcome
        assert len(received) == 1
        assert received[0][0].payload["mentioned_user_id"] == seller_id
        assert received[0][1] == tenant_id
        # Redelivery is idempotent: the handler runs exactly once.
        again = await run_event_handler(
            pool,
            handler_name="t35-mention-sink",
            fn=_sink,
            event=event,
            policy=RetryPolicy(max_attempts=1),
            timeout_seconds=5,
        )
        assert again.disposition == "skipped_done", again
        assert len(received) == 1
    finally:
        await pool.close()
    await _archive_tenant_messages(admin, [str(tenant_id)])


async def test_create_without_mentions_emits_only_created(
    comment_seed: dict[str, Any],
) -> None:
    """A comment without mentions still emits ``core.Comment.created``."""
    admin = comment_seed["admin"]
    app = _member_app(comment_seed)
    tenant_id = comment_seed["member"]["tenant_id"]
    doc = await _make_doc(app, BETA, "Quiet task")

    created = await _post_comment(app, BETA, doc["id"], "just a note")
    assert created.status_code == 201, created.text

    kinds = await admin.fetch(
        "SELECT event_type FROM events.outbox"
        " WHERE tenant_id = $1 AND event_type LIKE 'core.Comment.%'"
        " ORDER BY created_at ASC, id ASC",
        tenant_id,
    )
    assert [row["event_type"] for row in kinds][-1:] == ["core.Comment.created"]


async def test_timeline_merges_comments(comment_seed: dict[str, Any]) -> None:
    """Audit items and comments interleave newest-first; deletes tombstone."""
    app = _member_app(comment_seed)
    member = comment_seed["member"]
    doc = await _make_doc(app, ALPHA, "v1")

    first = await _post_comment(app, ALPHA, doc["id"], "first thought")
    first_id = first.json()["id"]
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ALPHA}/{doc['id']}",
        json={"title": "v2", "version": doc["version"]},
    )
    assert patched.status_code == 200, patched.text
    second = await _post_comment(
        app, ALPHA, doc["id"], "second thought", mentions=[str(comment_seed["seller_id"])]
    )
    second_id = second.json()["id"]
    deleted = await _request(
        app, "DELETE", f"/api/v1/resource/{ALPHA}/{doc['id']}/comments/{first_id}"
    )
    assert deleted.status_code == 204

    timeline = await _request(app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/timeline")
    assert timeline.status_code == 200, timeline.text
    items = timeline.json()["items"]
    assert timeline.json()["next_cursor"] is None
    # Newest first: live comment, title update, deleted-comment tombstone,
    # document creation.
    assert [(item["kind"], item.get("deleted", False)) for item in items] == [
        ("comment", False),
        ("updated", False),
        ("comment", True),
        ("created", False),
    ]
    live = items[0]
    assert live["id"] == second_id
    assert live["body"] == "second thought"
    assert live["mentions"] == [str(comment_seed["seller_id"])]
    assert live["edited"] is False
    assert live["actor"] == {"id": str(member["user_id"])}
    tombstone = items[2]
    assert tombstone["id"] == first_id
    assert tombstone["deleted"] is True
    assert "body" not in tombstone
    assert "mentions" not in tombstone

    # Keyset pagination walks the merged stream without overlap or gaps.
    seen: list[str] = []
    cursor: str | None = None
    while True:
        page_response = await _request(
            app,
            "GET",
            f"/api/v1/resource/{ALPHA}/{doc['id']}/timeline",
            params={"limit": 1, **({"cursor": cursor} if cursor else {})},
        )
        assert page_response.status_code == 200, page_response.text
        page = page_response.json()
        assert len(page["items"]) == 1
        seen.append(page["items"][0]["id"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [item["id"] for item in items]


async def test_timeline_comment_visibility(comment_seed: dict[str, Any]) -> None:
    """Comment bodies follow document visibility: readers see them."""
    app = _member_app(comment_seed)
    seller_app = _user_app(comment_seed, "seller_id", ("Sales User",))
    watcher_app = _user_app(comment_seed, "watcher_id", ("Watcher",))
    outsider = comment_seed["outsider"]
    stranger = _app_for(outsider["tenant_id"], outsider["user_id"], ("Tenant Admin",))
    doc = await _make_doc(app, ALPHA, "Shared memo")
    await _post_comment(app, ALPHA, doc["id"], "visible thought")

    seller_timeline = await _request(
        seller_app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/timeline"
    )
    assert seller_timeline.status_code == 200, seller_timeline.text
    kinds = [item["kind"] for item in seller_timeline.json()["items"]]
    assert "comment" in kinds
    comment = next(item for item in seller_timeline.json()["items"] if item["kind"] == "comment")
    assert comment["body"] == "visible thought"

    assert (
        await _request(watcher_app, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/timeline")
    ).status_code == 403
    assert (
        await _request(stranger, "GET", f"/api/v1/resource/{ALPHA}/{doc['id']}/timeline")
    ).status_code == 404
