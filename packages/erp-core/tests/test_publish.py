"""After-commit publishes instead of NOTIFY triggers (issue #361).

``erp_core.data.publish`` sends what a transaction published only once it
commits (one message per channel), and nothing for rolled-back work; the
metadata tables publish ``meta_changed`` through kernel after-write hooks
(``erp_core.kernel.meta_changed``) and the outbox writers publish
``outbox_events`` (``erp_core.outbox``). These tests replace the pgTAP
checks of the former triggers and fail when a publish is removed.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import RowChange, WriteEvent, delete, insert, update, write_hooks
from erp_core.data import publish as publish_module
from erp_core.data.publish import PublishScope, publish, publishing_transaction
from erp_core.data.write_hooks import WriteOp
from erp_core.db import close_pool, engine_transaction_for, get_pool
from erp_core.kernel.meta_changed import (
    META_CHANGED_CHANNEL,
    META_CHANGED_TABLES,
    merge_scopes,
    publish_on_meta_write,
)
from erp_core.metadata.sync import ENTITY, INSTALLED_MODULE, PATCH, bump_metadata_version
from erp_core.outbox import OUTBOX_CHANNEL
from erp_core.tables import CUSTOMIZATION, TENANT_MODULE
from erp_core.testing import create_identity_user, delete_identity_user, record_published
from erp_core.testing.notifications import PublishedMessage

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
REPO = Path(__file__).resolve().parents[3]

CHANNEL = "tq_publish_probe"


class _RollbackError(Exception):
    """Raised to roll a transaction back."""


def _scope(tenant: str | None = None, entity: str | None = None, module: str | None = None) -> str:
    return json.dumps({"tenant_id": tenant, "entity_key": entity, "module": module})


# ---------------------------------------------------------------------------
# Coalescing (no database)
# ---------------------------------------------------------------------------


def test_merge_scopes_keeps_what_all_payloads_agree_on() -> None:
    assert json.loads(merge_scopes([_scope("t1", "a.A"), _scope("t1", "a.B")])) == {
        "tenant_id": "t1",
        "entity_key": None,
        "module": None,
    }
    assert json.loads(merge_scopes([_scope("t1", "a.A"), _scope("t2", "a.A")])) == {
        "tenant_id": None,
        "entity_key": "a.A",
        "module": None,
    }
    # A module sync and anything else: evict everything.
    assert json.loads(merge_scopes([_scope(module="sales"), _scope("t1", "a.A")])) == {
        "tenant_id": None,
        "entity_key": None,
        "module": None,
    }
    assert json.loads(merge_scopes([_scope(module="sales"), _scope(module="sales")])) == {
        "tenant_id": None,
        "entity_key": None,
        "module": "sales",
    }


def test_merge_never_narrows_a_module_scope_to_one_tenant() -> None:
    """A module payload without an entity evicts everything: merging keeps that."""
    everything = {"tenant_id": None, "entity_key": None, "module": None}
    assert json.loads(merge_scopes([_scope("t1", module="sales"), _scope("t1")])) == everything
    assert json.loads(merge_scopes([_scope("t1"), _scope(module="sales")])) == everything


async def test_the_after_commit_send_survives_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request cancelled between its commit and the send still publishes."""
    started = asyncio.Event()
    release = asyncio.Event()
    sent: list[list[tuple[str, str]]] = []

    async def slow_send(_raw: object, messages: list[tuple[str, str]]) -> None:
        started.set()
        await release.wait()
        sent.append(list(messages))

    class _Connection:
        """Stands in for the raw connection (scopes are kept per connection)."""

    monkeypatch.setattr("erp_core.data.publish._send", slow_send)
    scope = PublishScope(_Connection())
    scope.record(CHANNEL, "kept")
    task = asyncio.create_task(scope.committed())
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    assert not task.done()  # it waits for the send instead of leaving it in flight
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sent == [[(CHANNEL, "kept")]]


def test_scope_sends_one_message_per_channel() -> None:
    scope = PublishScope(object())
    for _ in range(50):
        scope.record(OUTBOX_CHANNEL, "")
    scope.record(META_CHANGED_CHANNEL, _scope("t1", "a.A"))
    scope.record(META_CHANGED_CHANNEL, _scope("t1", "a.B"))
    assert scope.pending() == [
        (OUTBOX_CHANNEL, ""),
        (META_CHANGED_CHANNEL, merge_scopes([_scope("t1", "a.A"), _scope("t1", "a.B")])),
    ]


def test_every_compilation_input_publishes_meta_changed() -> None:
    """The ten tables the triggers watched carry the kernel hook."""
    assert set(META_CHANGED_TABLES) == {
        "meta.entity",
        "meta.field",
        "meta.view",
        "meta.patch",
        "meta.permission",
        "meta.record_rule",
        "meta.customization",
        "meta.tenant_module",
        "meta.installed_module",
        "meta.workflow",
    }
    for table in META_CHANGED_TABLES:
        hooks = write_hooks.registrations(table, "after")
        assert any(
            entry.hook is publish_on_meta_write and entry.module is None for entry in hooks
        ), table


class _Recorder:
    """A connection stand-in for the hook: records the published payloads."""

    def __init__(self) -> None:
        self.scope = PublishScope(object())

    async def fetch(self, _sql: str, targets: list[str]) -> list[dict[str, str | None]]:
        known = ("a.Order", "a.Order.items")
        return [
            {
                "target": target,
                "entity_key": max(
                    (k for k in known if target == k or target.startswith(k + ".")),
                    key=len,
                    default=None,
                ),
            }
            for target in targets
        ]


@pytest.mark.parametrize(
    ("table", "old", "new", "expected"),
    [
        ("meta.entity", None, {"key": "a.Order"}, _scope(entity="a.Order")),
        ("meta.entity", {"key": "a.Order"}, None, _scope(entity="a.Order")),
        ("meta.field", None, {"entity_key": "a.Order"}, _scope(entity="a.Order")),
        ("meta.view", {"entity_key": "a.Order"}, None, _scope(entity="a.Order")),
        ("meta.permission", None, {"entity_key": "a.Order"}, _scope(entity="a.Order")),
        ("meta.record_rule", None, {"entity_key": "a.Order"}, _scope(entity="a.Order")),
        ("meta.workflow", None, {"entity_key": "a.Order"}, _scope(entity="a.Order")),
        ("meta.patch", None, {"target": "a.Order.form"}, _scope(entity="a.Order")),
        (
            "meta.customization",
            None,
            {"tenant_id": "t1", "target": "a.Order.items.grid"},
            _scope("t1", "a.Order.items"),
        ),
        (
            "meta.customization",
            {"tenant_id": "t1", "target": "theme"},
            None,
            _scope("t1"),
        ),
        ("meta.tenant_module", None, {"tenant_id": "t1", "module": "sales"}, _scope("t1")),
        ("meta.installed_module", None, {"name": "sales"}, _scope(module="sales")),
    ],
)
async def test_hook_payload_matches_the_trigger(
    monkeypatch: pytest.MonkeyPatch,
    table: str,
    old: dict[str, str] | None,
    new: dict[str, str] | None,
    expected: str,
) -> None:
    sent: list[tuple[str, str]] = []

    async def fake_publish(_connection: object, channel: str, payload: str = "") -> None:
        sent.append((channel, payload))

    monkeypatch.setattr("erp_core.kernel.meta_changed.publish", fake_publish)
    op: WriteOp = "delete" if new is None else "insert"
    event = WriteEvent(table, op, "after", [RowChange(old, new)], _Recorder())
    await publish_on_meta_write(event)
    assert [(channel, json.loads(payload)) for channel, payload in sent] == [
        (META_CHANGED_CHANNEL, json.loads(expected))
    ]


async def test_hook_merges_a_batch_into_one_message(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    async def fake_publish(_connection: object, _channel: str, payload: str = "") -> None:
        sent.append(payload)

    monkeypatch.setattr("erp_core.kernel.meta_changed.publish", fake_publish)
    changes = [RowChange(None, {"entity_key": f"a.E{n}"}) for n in range(20)]
    await publish_on_meta_write(WriteEvent("meta.field", "insert", "after", changes, _Recorder()))
    assert [json.loads(payload) for payload in sent] == [json.loads(_scope())]


def test_every_outbox_insert_publishes() -> None:
    """Each function that inserts ``events.outbox`` rows wakes the dispatcher.

    Scans the sources: a call writing ``OUTBOX`` (insert, insert_many,
    upsert, raw_write) must sit in a function that also calls
    ``publish_outbox``.
    """
    writers = {"insert", "insert_many", "upsert", "upsert_many", "raw_write"}
    roots = [REPO / "packages", REPO / "apps", REPO / "modules", REPO / "tools"]
    found: list[str] = []
    for root in roots:
        for path in root.rglob("*.py"):
            if "tests" in path.parts or ".venv" in path.parts or "node_modules" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
                names = {
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else getattr(node.func, "attr", "")
                    for node in calls
                }
                writes_outbox = any(
                    (
                        node.func.id
                        if isinstance(node.func, ast.Name)
                        else getattr(node.func, "attr", "")
                    )
                    in writers
                    and len(node.args) > 1
                    and isinstance(node.args[1], ast.Name)
                    and node.args[1].id == "OUTBOX"
                    for node in calls
                )
                if writes_outbox:
                    found.append(f"{path.relative_to(REPO)}:{function.name}")
                    assert "publish_outbox" in names, f"{path}:{function.name} writes OUTBOX"
    # The known writers: the kernel emit, the API's document events, the SLA job.
    assert len(found) >= 3, found


# ---------------------------------------------------------------------------
# The transport, against Postgres
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest.mark.db
async def test_published_only_after_commit_and_once_per_channel(
    admin: asyncpg.Connection,
) -> None:
    async with record_published(ADMIN_DSN, CHANNEL) as published:
        async with publishing_transaction(admin):
            for _ in range(5):
                await publish(admin, CHANNEL, "x")
            await publish(admin, CHANNEL, "y")
            assert await published.settle() == []  # nothing before the commit
        await published.wait_for(lambda m: m.payload == "y")
        assert [m.payload for m in await published.settle()] == ["x", "y"]


@pytest.mark.db
async def test_nothing_is_published_for_a_rollback(admin: asyncpg.Connection) -> None:
    async with record_published(ADMIN_DSN, CHANNEL) as published:
        with contextlib.suppress(_RollbackError):
            async with publishing_transaction(admin):
                await publish(admin, CHANNEL, "lost")
                raise _RollbackError
        assert await published.settle() == []


@pytest.mark.db
async def test_a_rolled_back_savepoint_drops_only_its_own_messages(
    admin: asyncpg.Connection,
) -> None:
    async with record_published(ADMIN_DSN, CHANNEL) as published:
        async with publishing_transaction(admin):
            await publish(admin, CHANNEL, "kept")
            with contextlib.suppress(_RollbackError):
                async with publishing_transaction(admin):
                    await publish(admin, CHANNEL, "dropped")
                    raise _RollbackError
            async with publishing_transaction(admin):
                await publish(admin, CHANNEL, "inner")
            assert await published.settle() == []  # the savepoint does not send
        await published.wait_for(lambda m: m.payload == "inner")
        assert [m.payload for m in await published.settle()] == ["kept", "inner"]


@pytest.mark.db
async def test_without_a_scope_the_message_follows_the_transaction(
    admin: asyncpg.Connection,
) -> None:
    async with record_published(ADMIN_DSN, CHANNEL) as published:
        await publish(admin, CHANNEL, "autocommit")  # no transaction: at once
        await published.wait_for(lambda m: m.payload == "autocommit")
        published.clear()
        with contextlib.suppress(_RollbackError):
            async with admin.transaction():
                await publish(admin, CHANNEL, "foreign-rolled-back")
                raise _RollbackError
        async with admin.transaction():
            await publish(admin, CHANNEL, "foreign-committed")
            assert await published.settle() == []
        await published.wait_for(lambda m: m.payload == "foreign-committed")
        assert [m.payload for m in await published.settle()] == ["foreign-committed"]


@pytest.mark.db
async def test_a_failed_send_raises_inside_a_live_transaction_only(
    admin: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    """A failing pg_notify must not turn the caller's COMMIT into a silent rollback.

    Inside a live transaction the error reaches the caller; after a commit
    (autocommit, or a scope that already committed) it is only logged.
    """
    too_long = "x" * 9000  # past pg_notify's 8000-byte payload limit
    transaction = admin.transaction()
    await transaction.start()
    try:
        with pytest.raises(asyncpg.InvalidParameterValueError):
            await publish(admin, CHANNEL, too_long)
    finally:
        await transaction.rollback()
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="erp_core.data.publish"):
        await publish(admin, CHANNEL, too_long)  # autocommit: logged, not raised
    assert [r.message for r in caplog.records] == ["publishing 1 message(s) failed"]
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="erp_core.data.publish"):
        async with publishing_transaction(admin):
            await publish(admin, CHANNEL, too_long)  # sent after the commit: logged
    assert [r.message for r in caplog.records] == ["publishing 1 message(s) failed"]
    assert await admin.fetchval("SELECT 1") == 1  # the connection is usable


@pytest.mark.db
async def test_several_connections_publish_independently(admin: asyncpg.Connection) -> None:
    other = await asyncpg.connect(ADMIN_DSN)
    try:
        async with record_published(ADMIN_DSN, CHANNEL) as published:
            async with publishing_transaction(admin):
                await publish(admin, CHANNEL, "first")
                with contextlib.suppress(_RollbackError):
                    async with publishing_transaction(other):
                        await publish(other, CHANNEL, "second")
                        raise _RollbackError
            await published.wait_for(lambda m: m.payload == "first")
            assert [m.payload for m in await published.settle()] == ["first"]
    finally:
        await other.close()


# ---------------------------------------------------------------------------
# meta_changed from the metadata tables, through the write layer
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def tenant(admin: asyncpg.Connection) -> AsyncIterator[UUID]:
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Publish {tenant_id.hex[:8]}",
        f"pub-{tenant_id.hex[:12]}",
    )
    try:
        yield tenant_id
    finally:
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)


def _is_scope(expected: dict[str, str | None]) -> Callable[[PublishedMessage], bool]:
    return lambda m: m.channel == META_CHANGED_CHANNEL and m.json() == expected


@pytest.mark.db
async def test_catalogue_writes_publish_meta_changed_after_commit(
    admin: asyncpg.Connection,
) -> None:
    key = f"tap.Pub{uuid.uuid4().hex[:8]}"
    async with record_published(ADMIN_DSN, META_CHANGED_CHANNEL) as published:
        try:
            async with publishing_transaction(admin):
                await insert(
                    admin,
                    ENTITY,
                    {
                        "key": key,
                        "module": "tap",
                        "table_name": "tap.x",
                        "label": "X",
                        "definition": "{}",
                    },
                )
                await update(admin, ENTITY, key, {"label": "Y"})
                assert await published.settle() == []
            await published.wait_for(
                _is_scope({"tenant_id": None, "entity_key": key, "module": None})
            )
            assert len(await published.settle()) == 1  # one message for the transaction

            published.clear()
            with contextlib.suppress(_RollbackError):
                async with publishing_transaction(admin):
                    await update(admin, ENTITY, key, {"label": "Z"})
                    raise _RollbackError
            assert await published.settle() == []
        finally:
            await delete(admin, ENTITY, key)
        await published.wait_for(_is_scope({"tenant_id": None, "entity_key": key, "module": None}))


@pytest.mark.db
async def test_customization_and_patch_name_their_entity(
    admin: asyncpg.Connection, tenant: UUID
) -> None:
    key = f"tap.Pub{uuid.uuid4().hex[:8]}"
    await insert(
        admin,
        ENTITY,
        {"key": key, "module": "tap", "table_name": "tap.x", "label": "X", "definition": "{}"},
    )
    try:
        async with record_published(ADMIN_DSN, META_CHANGED_CHANNEL) as published:
            async with publishing_transaction(admin):
                await insert(
                    admin,
                    CUSTOMIZATION,
                    {"target": f"{key}.form", "kind": "view_patch", "payload": "{}"},
                    tenant_id=tenant,
                )
            await published.wait_for(
                _is_scope({"tenant_id": str(tenant), "entity_key": key, "module": None})
            )
            published.clear()
            patch = await insert(
                admin,
                PATCH,
                {"module": "tap", "target": key, "kind": "entity_patch", "payload": "{}"},
            )
            await published.wait_for(
                _is_scope({"tenant_id": None, "entity_key": key, "module": None})
            )
            await delete(admin, PATCH, patch["id"])
    finally:
        await delete(admin, ENTITY, key)


@pytest.mark.db
async def test_module_rows_publish_their_scope(admin: asyncpg.Connection, tenant: UUID) -> None:
    async with record_published(ADMIN_DSN, META_CHANGED_CHANNEL) as published:
        async with publishing_transaction(admin):
            await insert(
                admin, TENANT_MODULE, {"module": "tap_probe", "state": "enabled"}, tenant_id=tenant
            )
        await published.wait_for(
            _is_scope({"tenant_id": str(tenant), "entity_key": None, "module": None})
        )
        published.clear()
        name = f"tap_{uuid.uuid4().hex[:8]}"
        await insert(
            admin, INSTALLED_MODULE, {"name": name, "version": "0.0.1", "state": "installed"}
        )
        await published.wait_for(_is_scope({"tenant_id": None, "entity_key": None, "module": name}))
        await delete(admin, INSTALLED_MODULE, name)


@pytest.mark.db
async def test_metadata_version_bumps_in_python(admin: asyncpg.Connection) -> None:
    transaction = admin.transaction()
    await transaction.start()
    try:
        before = await admin.fetchval("SELECT version FROM meta.metadata_version WHERE id = 1")
        assert await bump_metadata_version(admin) == before + 1
        assert await bump_metadata_version(admin) == before + 2
        stored = await admin.fetchval("SELECT version FROM meta.metadata_version WHERE id = 1")
        assert stored == before + 2
    finally:
        await transaction.rollback()


# ---------------------------------------------------------------------------
# outbox_events from the engine transaction
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def member(admin: asyncpg.Connection, tenant: UUID) -> AsyncIterator[UUID]:
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"publish-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant,
        user_id,
        role_id,
    )
    try:
        yield user_id
    finally:
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant)
        await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant)
        await admin.execute("DELETE FROM core.tenant_member WHERE tenant_id = $1", tenant)
        await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await delete_identity_user(admin, user_id)
        await close_pool()


@pytest.mark.db
async def test_engine_transaction_wakes_the_dispatcher_once_after_commit(
    tenant: UUID, member: UUID
) -> None:
    async with record_published(ADMIN_DSN, OUTBOX_CHANNEL) as published:
        async with engine_transaction_for(user_id=str(member), tenant_id=str(tenant)) as tx:
            for n in range(3):
                await tx.emit("tap.probe.happened", {"n": n})
            assert await published.settle() == []
        await published.wait_for(lambda m: m.channel == OUTBOX_CHANNEL)
        assert len(await published.settle()) == 1

        published.clear()
        with contextlib.suppress(_RollbackError):
            async with engine_transaction_for(user_id=str(member), tenant_id=str(tenant)) as tx:
                await tx.emit("tap.probe.happened")
                raise _RollbackError
        assert await published.settle() == []


# ---------------------------------------------------------------------------
# Cancellation while the after-commit send is on the wire
# ---------------------------------------------------------------------------


def _slow_send(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Make every send take 0.3 s on its own connection; returns "send started"."""
    started = asyncio.Event()
    real_send = publish_module._send

    async def slow_send(raw: asyncpg.Connection, messages: list[tuple[str, str]]) -> None:
        started.set()
        await raw.execute("SELECT pg_sleep(0.3)")
        await real_send(raw, messages)

    monkeypatch.setattr(publish_module, "_send", slow_send)
    return started


async def _cancel_when(started: asyncio.Event, task: asyncio.Task[None]) -> None:
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):  # not InterfaceError
        await task


@pytest.mark.db
async def test_cancelled_request_still_publishes_and_returns_a_healthy_connection(
    monkeypatch: pytest.MonkeyPatch, tenant: UUID, member: UUID
) -> None:
    started = _slow_send(monkeypatch)

    async def request() -> None:
        async with engine_transaction_for(user_id=str(member), tenant_id=str(tenant)) as tx:
            await tx.emit("tap.probe.cancelled")

    async with record_published(ADMIN_DSN, OUTBOX_CHANNEL) as published:
        await _cancel_when(started, asyncio.create_task(request()))
        await published.wait_for(lambda m: m.channel == OUTBOX_CHANNEL)
    pool = await get_pool()
    async with pool.acquire() as connection:
        assert await connection.fetchval("SELECT 1") == 1
    async with engine_transaction_for(user_id=str(member), tenant_id=str(tenant)) as tx:
        assert await tx.connection.fetchval("SELECT 1") == 1


@pytest.mark.db
async def test_cancelled_publishing_transaction_on_a_pool_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Top level and nested in a plain transaction: no collision with release or ROLLBACK."""
    pool = await asyncpg.create_pool(ADMIN_DSN, min_size=1, max_size=1)
    try:

        async def top_level() -> None:
            async with pool.acquire() as connection, publishing_transaction(connection):
                await publish(connection, CHANNEL, "top-level")

        async def nested() -> None:
            async with (
                pool.acquire() as connection,
                connection.transaction(),
                publishing_transaction(connection),
            ):
                await publish(connection, CHANNEL, "nested")

        async with record_published(ADMIN_DSN, CHANNEL) as published:
            started = _slow_send(monkeypatch)
            await _cancel_when(started, asyncio.create_task(top_level()))
            await published.wait_for(lambda m: m.payload == "top-level")

            started.clear()
            await _cancel_when(started, asyncio.create_task(nested()))
            # The cancelled outer transaction rolled back: its message is gone.
            assert [m.payload for m in await published.settle()] == ["top-level"]

        async with pool.acquire() as connection:  # the one pooled connection
            assert not connection.is_in_transaction()
            assert await connection.fetchval("SELECT 1") == 1
    finally:
        await pool.close()
