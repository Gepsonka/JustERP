"""The write API through the SDK, on the in-memory double (issue #356).

The same write functions run against :class:`InMemoryTables`: column checks,
tenant injection, the expressions and predicates, and the write hooks with
their batches behave as on Postgres (``test_writes.py``), without a database.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core import sdk
from erp_core.testing import InMemoryTables, NoDatabaseError, memory_engine

ITEM = sdk.Table("t356.item", columns=("code", "qty", "status", "tags"))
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
    assert sdk.SDK_VERSION == "1.1.0"
    for name in ("Table", "insert", "update_where", "upsert_many", "raw_write", "after_write"):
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
            conn, ITEM, {"tags": sdk.JsonbMerge({"x": 1})}, {"qty": sdk.Ge(1)}
        )
    ] == ["A", "B"]
    assert [r["code"] for r in await sdk.delete_where(conn, ITEM, {"status": sdk.Ne(None)})] == [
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
            conn, ITEM, "DELETE FROM t356.item WHERE tenant_id = $1", TENANT_A, op="delete"
        )
    with pytest.raises(NoDatabaseError):
        await conn.fetch("SELECT 1")
