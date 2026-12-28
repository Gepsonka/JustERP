"""The write API through the SDK, on the in-memory double (issue #356).

The same write functions run against :class:`InMemoryTables`: column checks,
tenant injection, the expressions and predicates, and the write hooks with
their batches behave as on Postgres (``test_writes.py``), without a database.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core import queue as job_queue
from erp_core import sdk
from erp_core.custom_entities.copies import Copy, _CopyOf
from erp_core.data import Expr, JsonbWithout, Predicate, publish
from erp_core.hooks import HOOK_EVENTS
from erp_core.kernel import directory
from erp_core.sdk import query as sdk_query
from erp_core.testing import InMemoryTables, NoDatabaseError, memory_engine

ITEM = sdk.Table(
    "t356m.item",
    columns=("code", "qty", "status", "tags", "version", "modified_at", "touched_at"),
    unique=(("tenant_id", "code"),),
    defaults={"status": "draft", "version": 0},
)
DELIVERY = sdk.Table("t356m.delivery", columns=("event_id", "status"), unique=(("event_id",),))
TENANT_A = UUID("00000000-0000-0000-0000-00000000000a")
TENANT_B = UUID("00000000-0000-0000-0000-00000000000b")


@pytest.fixture
def tables() -> InMemoryTables:
    return InMemoryTables()


@pytest.fixture
def events() -> Iterator[list[sdk.WriteEvent]]:
    seen: list[sdk.WriteEvent] = []

    async def record(event: sdk.WriteEvent) -> None:
        seen.append(event)

    registrations = [sdk.write_hooks.register(ITEM, record, when=w) for w in ("before", "after")]
    try:
        yield seen
    finally:
        for registration in registrations:
            registration.remove()


def test_sdk_version_announces_the_write_api() -> None:
    # 1.1.0 the write API, 1.2.0 document rules, 1.3.0 the audit helpers,
    # 1.4.0 the job queue send and the publishing transaction, 1.5.0 the
    # member addresses (the only sign-in data modules read), 1.6.0
    # ``skip_workflow`` on submit and cancel, 1.7.0 ``provided_fields``,
    # ``amended_from``, ``features`` and ``services`` on the hook context,
    # 1.8.0 ``query.sees_every_row``, 1.9.0 the
    # ``before_transition`` hook, 1.10.0 ``order_sql`` on the sort plan,
    # 1.11.0 ``new_rows`` on the hook context, 1.12.0 ``read_spec(alias=...)``
    # and ``query.resolve_link_column``, 1.13.0 ``emptied_fields`` on the hook
    # context, 1.14.0 ``erp_core.sdk.files`` and ``http.field_labels``, 1.15.0
    # the ``lock_sources`` hook and ``lock_new_documents``,
    # 1.16.0 the spec for ``query.row_to_document``, ``live_custom_fields`` and
    # ``lock_records``, 1.17.0 the finished files of a module and
    # ``erp_core.sdk.language``, 1.18.0 ``http.repeat_safe``, 1.19.0
    # ``sent_fields`` on the hook context, 1.20.0
    # ``query.amount_currency`` and ``query.places_sql``,
    # 1.21.0 ``read_documents``, 1.22.0 ``documents_of``, 1.24.0
    # ``erp_core.sdk.written`` and ``files.plain_cell``, 1.25.0
    # ``erp_core.definitions``, 1.26.0 ``erp_core.time_zones``, 1.27.0
    # ``forget_copies``, ``keeps_copies``, ``record_name`` and ``ANY_RECORD``,
    # 1.28.0 ``query.qualified`` of an entity made in the app is a query in brackets,
    # 1.30.0 ``enqueue_job``, 1.31.0 ``delete_document``.
    assert sdk.SDK_VERSION == "1.31.0"
    assert callable(sdk.query.amount_currency)
    assert callable(sdk.query.places_sql)
    assert list(inspect.signature(sdk.query.row_to_document).parameters) == ["row", "spec"]
    assert callable(sdk.live_custom_fields)
    assert callable(sdk.lock_records)
    assert callable(sdk.forget_copies)
    assert callable(sdk.keeps_copies)
    assert isinstance(sdk.SortPlan.order_sql, property)
    for member in (
        "provided_fields",
        "emptied_fields",
        "sent_fields",
        "amended_from",
        "new_rows",
        "features",
        "services",
    ):
        assert isinstance(getattr(sdk.HookContext, member), property), member
    assert "sees_every_row" in sdk_query.__all__
    assert "before_transition" in HOOK_EVENTS
    assert "lock_sources" in HOOK_EVENTS
    assert sdk.member_emails is directory.member_emails
    assert sdk.queue_send is job_queue.send
    assert sdk.enqueue_job is job_queue.enqueue_job
    assert sdk.QueueError is job_queue.QueueError
    assert sdk.publishing_transaction is publish.publishing_transaction
    for name in (
        "Table",
        "insert",
        "update_where",
        "upsert_many",
        "raw_write",
        "after_write",
        "register_document_rules",
        "ensure_catalog_hooks",
        "audit_table",
        "audit_scrub",
        "unaudit_table",
    ):
        assert name in sdk.__all__


async def test_rows_are_written_per_tenant(tables: InMemoryTables) -> None:
    conn_a = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    conn_b = memory_engine(tenant_id=TENANT_B, tables=tables).tx.connection
    row = await sdk.insert(conn_a, ITEM, {"code": "A", "qty": Decimal(1)})
    await sdk.insert(conn_b, ITEM, {"code": "A", "qty": Decimal(9)})
    assert row["tenant_id"] == TENANT_A
    assert isinstance(row["id"], UUID)
    changed = await sdk.update_where(conn_a, ITEM, {"qty": sdk.Increment(2)}, {"code": "A"})
    assert [r["qty"] for r in changed] == [Decimal(3)]
    assert [r["qty"] for r in tables.rows(ITEM, tenant_id=TENANT_B)] == [Decimal(9)]
    assert await sdk.delete(conn_b, ITEM, row["id"]) is None


async def test_predicates_and_expressions(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    await sdk.insert_many(
        conn,
        ITEM,
        [{"code": "A", "qty": 1, "status": "void"}, {"code": "B", "qty": 5}, {"code": "C"}],
    )
    assert [
        r["code"]
        for r in await sdk.update_where(
            conn, ITEM, {"tags": sdk.JsonbMerge({"x": 1})}, {"qty": sdk.Ne(None)}
        )
    ] == ["A", "B"]
    assert [r["code"] for r in await sdk.delete_where(conn, ITEM, {"status": sdk.Ne("draft")})] == [
        "A"
    ]
    assert [r["code"] for r in await sdk.delete_where(conn, ITEM, {"code": sdk.In(["C"])})] == ["C"]
    (remaining,) = tables.rows(ITEM)
    assert json.loads(remaining["tags"]) == {"x": 1}


async def test_upserts_follow_the_conflict_columns(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    await sdk.insert(conn, ITEM, {"code": "A", "qty": 1})
    rows = await sdk.upsert_many(
        conn,
        ITEM,
        [{"code": "A", "qty": 4}, {"code": "B", "qty": 2}],
        conflict=["code"],
        update={"qty": sdk.AddExcluded()},
    )
    assert {r["code"]: r["qty"] for r in rows} == {"A": 5, "B": 2}
    assert await sdk.upsert(conn, ITEM, {"code": "A", "qty": 0}, conflict=["code"]) is None


async def test_hooks_fire_once_per_batch_with_old_and_new(
    tables: InMemoryTables, events: list[sdk.WriteEvent]
) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    rows = await sdk.insert_many(conn, ITEM, [{"code": f"P{i}", "qty": i} for i in range(5)])
    assert [(e.op, e.when, len(e.changes)) for e in events] == [
        ("insert", "before", 5),
        ("insert", "after", 5),
    ]
    events.clear()
    await sdk.update_where(conn, ITEM, {"status": "open"}, {"qty": sdk.Lt(3)})
    before, after = events
    assert [c.old["qty"] for c in before.changes if c.old] == [0, 1, 2]
    assert all(c.new and c.new["status"] == "open" for c in after.changes)
    assert {c.old["id"] for c in after.changes if c.old} == {r["id"] for r in rows[:3]}


async def test_a_raising_before_hook_stops_the_write(tables: InMemoryTables) -> None:
    async def refuse(event: sdk.WriteEvent) -> None:
        raise ValueError("refused")

    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    registration = sdk.write_hooks.register(ITEM, refuse, when="before")
    try:
        with pytest.raises(ValueError, match="refused"):
            await sdk.insert(conn, ITEM, {"code": "X"})
    finally:
        registration.remove()
    assert tables.rows(ITEM) == []


async def test_the_double_keeps_the_write_rules(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    row = await sdk.insert(conn, ITEM, {"code": "A"})
    with pytest.raises(asyncpg.UniqueViolationError):
        await sdk.insert(conn, ITEM, {"code": "B", "id": row["id"]})
    with pytest.raises(sdk.WriteError, match="no writable column"):
        await sdk.insert(conn, ITEM, {"secret": 1})
    with pytest.raises(sdk.WriteError, match="set by the write layer"):
        await sdk.insert(conn, ITEM, {"code": "C", "tenant_id": uuid4()})
    with pytest.raises(NoDatabaseError):
        await sdk.raw_write(
            conn, ITEM, "DELETE FROM t356m.item WHERE tenant_id = $1", TENANT_A, op="delete"
        )
    with pytest.raises(NoDatabaseError):
        await conn.fetch("SELECT 1")


# ---------------------------------------------------------------------------
# Postgres semantics of the double (round 2, item 4)
# ---------------------------------------------------------------------------
async def test_a_failing_write_leaves_no_partial_rows(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    await sdk.insert(conn, ITEM, {"code": "A"})
    with pytest.raises(asyncpg.UniqueViolationError):
        await sdk.insert_many(conn, ITEM, [{"code": "B"}, {"code": "A"}])
    assert [row["code"] for row in tables.rows(ITEM)] == ["A"]


async def test_a_raising_after_hook_undoes_the_write(tables: InMemoryTables) -> None:
    async def refuse(event: sdk.WriteEvent) -> None:
        raise ValueError("refused after")

    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    row = await sdk.insert(conn, ITEM, {"code": "A", "qty": 1})
    registration = sdk.write_hooks.register(ITEM, refuse, when="after")
    try:
        with pytest.raises(ValueError, match="refused after"):
            await sdk.update(conn, ITEM, row["id"], {"qty": 2})
    finally:
        registration.remove()
    assert [r["qty"] for r in tables.rows(ITEM)] == [1]


async def test_a_transaction_rolls_back_every_write_inside_it(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    await sdk.insert(conn, ITEM, {"code": "A"})

    async def write_then_fail() -> None:
        async with conn.transaction():
            await sdk.insert(conn, ITEM, {"code": "B"})
            await sdk.delete_where(conn, ITEM, {"code": "A"})
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await write_then_fail()
    assert [row["code"] for row in tables.rows(ITEM)] == ["A"]
    transaction = tables.transaction()
    await transaction.start()
    await sdk.insert(conn, ITEM, {"code": "C"})
    await transaction.rollback()
    assert [row["code"] for row in tables.rows(ITEM)] == ["A"]


async def test_defaults_unique_constraints_and_null_arithmetic(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    row = await sdk.insert(conn, ITEM, {"code": "A"})
    assert (row["status"], row["version"], row["qty"]) == ("draft", 0, None)
    bumped = await sdk.update(conn, ITEM, row["id"], {"qty": sdk.Increment(2)})
    assert bumped is not None
    assert bumped["qty"] is None
    with pytest.raises(asyncpg.UniqueViolationError):
        await sdk.insert(conn, ITEM, {"code": "A"})
    with pytest.raises(asyncpg.CardinalityViolationError):
        await sdk.upsert_many(
            conn, ITEM, [{"code": "B"}, {"code": "B"}], conflict=["code"], update=["qty"]
        )
    assert [r["code"] for r in tables.rows(ITEM)] == ["A"]
    assert await sdk.update_where(conn, ITEM, {"qty": 1}, {"qty": sdk.NotIn([5])}) == []


async def test_module_hooks_follow_the_configured_modules() -> None:
    tables = InMemoryTables(enabled_modules={TENANT_A: {"sales"}})
    calls: list[tuple[str, UUID | None]] = []

    async def module_hook(event: sdk.WriteEvent) -> None:
        calls.append(("sales", event.tenant_id))

    async def kernel_hook(event: sdk.WriteEvent) -> None:
        calls.append(("kernel", event.tenant_id))

    registrations = [
        sdk.write_hooks.register(ITEM, module_hook, when="after", module="sales"),
        sdk.write_hooks.register(ITEM, kernel_hook, when="after"),
    ]
    try:
        for tenant in (TENANT_A, TENANT_B):
            conn = memory_engine(tenant_id=tenant, tables=tables).tx.connection
            await sdk.insert(conn, ITEM, {"code": "A"})
    finally:
        for registration in registrations:
            registration.remove()
    assert calls == [("sales", TENANT_A), ("kernel", TENANT_A), ("kernel", TENANT_B)]


async def test_decorators_take_the_owning_module() -> None:
    tables = InMemoryTables(enabled_modules={TENANT_A: set()})
    calls: list[str] = []

    @sdk.before_write(ITEM, module="sales")
    async def owned(event: sdk.WriteEvent) -> None:
        calls.append("owned")

    try:
        conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
        await sdk.insert(conn, ITEM, {"code": "A"})
    finally:
        for registration in sdk.write_hooks.registrations(ITEM.name, "before"):
            if registration.hook is owned:
                registration.remove()
    assert calls == []


async def test_hooks_get_a_tenant_connection_and_may_assign(tables: InMemoryTables) -> None:
    seen: list[sdk.WriteEvent] = []

    async def stamp(event: sdk.WriteEvent) -> None:
        seen.append(event)
        if event.op == "update":
            event.assignments["version"] = sdk.Increment(1)
            event.assignments["modified_at"] = sdk.NOW

    registration = sdk.write_hooks.register(ITEM, stamp, when="before")
    try:
        row = await sdk.insert(tables, ITEM, {"code": "A"}, tenant_id=TENANT_A)
        updated = await sdk.update(tables, ITEM, row["id"], {"qty": 1}, tenant_id=TENANT_A)
    finally:
        registration.remove()
    assert updated is not None
    assert (updated["version"], updated["qty"]) == (1, 1)
    assert updated["modified_at"] is not None
    assert all(isinstance(event.connection, sdk.TenantConnection) for event in seen)
    assert seen[-1].assigned == {"qty", "version", "modified_at"}


async def test_time_expressions_and_coalesce(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    await sdk.insert_many(
        conn,
        ITEM,
        [
            {"code": "old", "touched_at": sdk.NowMinus(timedelta(days=2))},
            {"code": "new", "touched_at": sdk.NowPlus(timedelta(days=2))},
            {"code": "never"},
        ],
    )
    expired = await sdk.delete_where(conn, ITEM, {"touched_at": sdk.Lt(sdk.NOW)})
    assert [row["code"] for row in expired] == ["old"]
    filled = await sdk.update_where(
        conn, ITEM, {"touched_at": sdk.Coalesce(sdk.NOW)}, {"code": sdk.In(["new", "never"])}
    )
    by_code = {row["code"]: row["touched_at"] for row in filled}
    assert by_code["never"] is not None
    assert by_code["new"] > by_code["never"]


async def test_upserts_without_the_tenant_in_the_key(tables: InMemoryTables) -> None:
    conn_a = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    conn_b = memory_engine(tenant_id=TENANT_B, tables=tables).tx.connection
    await sdk.insert(conn_b, DELIVERY, {"event_id": "e1", "status": "b"})
    assert (
        await sdk.upsert(
            conn_a,
            DELIVERY,
            {"event_id": "e1", "status": "a"},
            conflict=["event_id"],
            update=["status"],
            tenant_in_conflict=False,
        )
        is None
    )
    assert [r["status"] for r in tables.rows(DELIVERY)] == ["b"]
    assert await sdk.upsert(conn_a, DELIVERY, {"event_id": "e1"}, conflict=None) is None
    assert await sdk.upsert(conn_a, DELIVERY, {"event_id": "e2"}, conflict=None) is not None


class _ScriptedTables(InMemoryTables):
    """The double, with a raw statement played by a Python stand-in."""

    def __init__(
        self, script: Callable[[InMemoryTables], Awaitable[list[dict[str, Any]]]], **kw: Any
    ) -> None:
        super().__init__(**kw)
        self._script = script

    async def run_raw(self, sql: str, args: Sequence[Any]) -> list[dict[str, Any]]:
        return await self._script(self)


async def test_raw_write_across_tenants_on_the_double() -> None:
    async def close_drafts(store: InMemoryTables) -> list[dict[str, Any]]:
        closed: list[dict[str, Any]] = []
        for tenant in (TENANT_A, TENANT_B):
            closed += await store.update_rows(ITEM, tenant, {"status": "open"}, {"status": "draft"})
        return closed

    tables = _ScriptedTables(close_drafts, enabled_modules={TENANT_A: {"t356m"}})
    for tenant in (TENANT_A, TENANT_B):
        await sdk.insert_many(tables, ITEM, [{"code": "A"}, {"code": "B"}], tenant_id=tenant)
    seen: list[sdk.WriteEvent] = []

    async def record(event: sdk.WriteEvent) -> None:
        seen.append(event)

    registrations = [
        sdk.write_hooks.register(ITEM, record, when="before"),
        sdk.write_hooks.register(ITEM, record, when="after", module="t356m"),
    ]
    try:
        rows = await sdk.raw_write(
            tables,
            ITEM,
            "UPDATE t356m.item SET status = 'open' WHERE status = 'draft' RETURNING *",
            op="update",
            pre_read={"status": "draft"},
            all_tenants=True,
        )
    finally:
        for registration in registrations:
            registration.remove()
    assert len(rows) == 4
    assert [(event.when, event.tenant_id, len(event.changes)) for event in seen] == [
        ("before", TENANT_A, 2),
        ("before", TENANT_B, 2),
        ("after", TENANT_A, 2),
    ]
    assert all(isinstance(event.connection, sdk.TenantConnection) for event in seen)
    assert {change.new["status"] for change in seen[-1].changes if change.new} == {"open"}


async def test_in_rows_on_the_double(tables: InMemoryTables) -> None:
    conn = memory_engine(tenant_id=TENANT_A, tables=tables).tx.connection
    await sdk.insert_many(conn, ITEM, [{"code": "A", "status": "open"}, {"code": "B"}])
    rows = await sdk.update_where(
        conn,
        ITEM,
        {"qty": 1},
        {("code", "status"): sdk.InRows([("A", "open"), ("B", "open"), ("B", None)])},
    )
    assert [row["code"] for row in rows] == ["A"]


def _subclasses(cls: type[object]) -> list[type[object]]:
    found: list[type[object]] = []
    direct: list[type[object]] = cls.__subclasses__()
    for sub in direct:
        found.append(sub)
        found.extend(_subclasses(sub))
    return found


_SAMPLES: dict[str, object] = {
    "Now": sdk.NOW,
    "NowPlus": sdk.NowPlus(timedelta(hours=1)),
    "NowMinus": sdk.NowMinus(timedelta(hours=1)),
    "Cast": sdk.Cast("x", "text"),
    "Increment": sdk.Increment(1),
    "JsonbMerge": sdk.JsonbMerge({"a": 1}),
    "JsonbWithout": JsonbWithout("a"),  # the kernel's own
    "Excluded": sdk.Excluded(),
    "AddExcluded": sdk.AddExcluded(),
    "Column": sdk.Column("qty"),
    "Append": sdk.Append("x"),
    "Coalesce": sdk.Coalesce(sdk.NOW),
    "_CopyOf": _CopyOf(Copy("number_1", "qty", "decimal", True), 1),  # the kernel's own
    "Like": sdk.Like("a%"),
    "Lt": sdk.Lt(sdk.Column("qty")),
    "Ne": sdk.Ne(None),
    "In": sdk.In([1]),
    "NotIn": sdk.NotIn([1]),
    "InRows": sdk.InRows([(1, 2)]),
}


def test_every_expression_and_predicate_evaluates_in_memory() -> None:
    now = datetime.now(UTC)
    row = {"qty": 1, "code": "a", "tags": None}
    classes = _subclasses(Expr) + _subclasses(Predicate)
    assert {cls.__name__ for cls in classes} == set(_SAMPLES)
    for cls in classes:
        sample = _SAMPLES[cls.__name__]
        assert type(sample) is cls
        if isinstance(sample, Expr):
            column = (
                "tags" if isinstance(sample, sdk.JsonbMerge | JsonbWithout | sdk.Append) else "qty"
            )
            sample.evaluate(column, row, {column: 2}, now)
        else:
            assert isinstance(sample, Predicate)
            current = (1, 2) if isinstance(sample, sdk.InRows) else 1
            sample.matches(current, row, now)
