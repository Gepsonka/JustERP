"""The single write path and its write hooks (issue #356).

Scratch tables in schema ``t356`` stand in for a kernel or module table and
its child table. Every test runs in one engine transaction on a
:class:`TenantConnection` (the runtime tenant guard is enforced in tests) and
rolls it back, so nothing persists.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any, Self
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import (
    NOW,
    AddExcluded,
    Append,
    Cast,
    Coalesce,
    Column,
    In,
    Increment,
    InRows,
    JsonbMerge,
    Like,
    Lt,
    Ne,
    NowMinus,
    NowPlus,
    RowChange,
    Table,
    TenantConnection,
    TenantScopeError,
    WriteError,
    WriteEvent,
    delete,
    delete_where,
    insert,
    insert_many,
    raw_write,
    update,
    update_where,
    upsert,
    upsert_many,
    write_hooks,
)
from erp_core.data.write_hooks import WriteOp, WriteWhen
from erp_core.data.writes import rowstore
from erp_core.modules.activation import DisablePlan, EnablePlan
from erp_core.modules.lifecycle import apply_disable_plan, apply_enable_plan
from erp_core.tables import TENANT_MODULE

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL",
    "postgresql://erp_engine:postgres@127.0.0.1:55433/justerp",
)

pytestmark = pytest.mark.db

ITEM = Table(
    "t356.item",
    columns=("code", "qty", "status", "tags", "touched_at", "version", "modified_at"),
)
LINE = Table("t356.item_line", columns=("parent_id", "idx", "note"))
ASSET = Table(
    "t356.asset", columns=("kind", "company_id", "path", "total", "done", "log", "expires_at")
)
#: A global table: ``queue`` is a global schema, so no tenant column.
SETTING = Table("queue.t356_setting", columns=("value",), key=("key",))
DELIVERY = Table("t356.delivery", columns=("event_id", "status"))

_SCHEMA = (
    "CREATE SCHEMA IF NOT EXISTS t356",
    """CREATE TABLE IF NOT EXISTS t356.item (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      tenant_id uuid NOT NULL,
      code text NOT NULL,
      qty numeric NOT NULL DEFAULT 0,
      status text NOT NULL DEFAULT 'draft',
      tags jsonb,
      touched_at timestamptz,
      version integer NOT NULL DEFAULT 0,
      modified_at timestamptz,
      UNIQUE (tenant_id, code)
    )""",
    """CREATE TABLE IF NOT EXISTS t356.delivery (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      tenant_id uuid NOT NULL,
      event_id text NOT NULL UNIQUE,
      status text
    )""",
    """CREATE TABLE IF NOT EXISTS t356.item_line (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      tenant_id uuid NOT NULL,
      parent_id uuid NOT NULL REFERENCES t356.item (id) ON DELETE CASCADE,
      idx integer NOT NULL DEFAULT 0,
      note text
    )""",
    "CREATE TABLE IF NOT EXISTS queue.t356_setting (key text PRIMARY KEY, value text)",
    "GRANT ALL ON queue.t356_setting TO erp_engine",
    """CREATE TABLE IF NOT EXISTS t356.asset (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      tenant_id uuid NOT NULL,
      kind text NOT NULL,
      company_id uuid,
      path text,
      total integer,
      done integer,
      log text,
      expires_at timestamptz
    )""",
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_asset_kind ON t356.asset (tenant_id, kind)"
        " WHERE company_id IS NULL"
    ),
    "GRANT USAGE ON SCHEMA t356 TO erp_engine",
    "GRANT ALL ON ALL TABLES IN SCHEMA t356 TO erp_engine",
)


#: What :class:`_Counting` records in its statement log when a savepoint is taken.
_SAVEPOINT = "SAVEPOINT"


class _Counting:
    """A connection proxy that counts the statements sent to Postgres."""

    def __init__(self, connection: asyncpg.Connection) -> None:
        self._connection = connection
        self.statements: list[str] = []
        self.order: list[str] = []  # the statements and the savepoints, in the order taken
        self.savepoints = 0

    def _record(self, query: str) -> None:
        self.statements.append(query)
        self.order.append(query)

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        self._record(query)
        rows: list[Any] = await self._connection.fetch(query, *args)
        return rows

    async def execute(self, query: str, *args: Any) -> str:
        self._record(query)
        status: str = await self._connection.execute(query, *args)
        return status

    async def executemany(self, query: str, args: Any) -> None:
        self._record(query)
        await self._connection.executemany(query, args)

    def transaction(self, **kwargs: Any) -> Any:
        self.savepoints += 1  # inside the test's transaction: a SAVEPOINT
        self.order.append(_SAVEPOINT)
        return self._connection.transaction(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


@pytest_asyncio.fixture(scope="module")
async def schema() -> AsyncIterator[None]:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for statement in _SCHEMA:
            await admin.execute(statement)
        yield
    finally:
        await admin.execute("DROP SCHEMA IF EXISTS t356 CASCADE")
        await admin.execute("DROP TABLE IF EXISTS queue.t356_setting")
        await admin.close()


@pytest_asyncio.fixture
async def raw(schema: None) -> AsyncIterator[_Counting]:
    connection = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    transaction = connection.transaction()
    await transaction.start()
    try:
        yield _Counting(connection)
    finally:
        await transaction.rollback()
        await connection.close()


@pytest.fixture
def tenant() -> UUID:
    return uuid.uuid4()


@pytest.fixture
def conn(raw: _Counting, tenant: UUID) -> TenantConnection:
    return TenantConnection(raw, tenant)


class _Recorder:
    """Registers before/after hooks on a table and records every event."""

    def __init__(self, *tables: Table, fail_before: bool = False) -> None:
        self.events: list[WriteEvent] = []
        self._fail_before = fail_before
        self._registrations = [
            write_hooks.register(table, self._hook, when=when)
            for table in tables
            for when in ("before", "after")
        ]

    async def _hook(self, event: WriteEvent) -> None:
        self.events.append(
            WriteEvent(
                table=event.table,
                op=event.op,
                when=event.when,
                changes=[RowChange(_copy(c.old), _copy(c.new)) for c in event.changes],
                connection=event.connection,
                tenant_id=event.tenant_id,
                raw=event.raw,
                assignments=dict(event.assignments),
            )
        )
        if self._fail_before and event.when == "before":
            raise RuntimeError("refused by the before hook")

    def remove(self) -> None:
        for registration in self._registrations:
            registration.remove()

    def of(self, when: str) -> list[WriteEvent]:
        return [event for event in self.events if event.when == when]


def _copy(row: dict[str, Any] | None) -> dict[str, Any] | None:
    return None if row is None else dict(row)


@pytest.fixture
def recorder() -> Iterator[_Recorder]:
    hooks = _Recorder(ITEM, LINE)
    try:
        yield hooks
    finally:
        hooks.remove()


# ---------------------------------------------------------------------------
# Statements without hooks
# ---------------------------------------------------------------------------
async def test_insert_injects_the_tenant_and_returns_the_row(
    conn: TenantConnection, tenant: UUID
) -> None:
    row = await insert(conn, ITEM, {"code": "A", "qty": Decimal(2)})
    assert row["tenant_id"] == tenant
    assert row["code"] == "A"
    assert row["status"] == "draft"


async def test_bulk_insert_without_hooks_is_one_statement(
    conn: TenantConnection, raw: _Counting
) -> None:
    rows = await insert_many(conn, ITEM, [{"code": f"B{i}", "qty": i} for i in range(500)])
    assert len(rows) == 500
    assert len(raw.statements) == 1
    assert raw.statements[0].startswith('INSERT INTO "t356"."item"')


async def test_bulk_insert_is_chunked_below_the_parameter_limit(
    conn: TenantConnection, raw: _Counting, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rowstore, "MAX_PARAMS", 30)
    rows = await insert_many(conn, ITEM, [{"code": f"C{i}", "qty": i} for i in range(25)])
    assert len(rows) == 25
    assert len(raw.statements) == 3  # 10 rows of 3 parameters per statement


async def test_rows_with_different_columns_take_defaults(conn: TenantConnection) -> None:
    rows = await insert_many(conn, ITEM, [{"code": "D1", "status": "open"}, {"code": "D2"}])
    assert [row["status"] for row in rows] == ["open", "draft"]


async def test_update_and_delete_by_key_and_predicate(
    conn: TenantConnection, raw: _Counting
) -> None:
    first, second, third = await insert_many(
        conn, ITEM, [{"code": "E1"}, {"code": "E2"}, {"code": "E3", "status": "void"}]
    )
    raw.statements.clear()
    updated = await update(conn, ITEM, first["id"], {"qty": Increment(5), "touched_at": NOW})
    assert updated is not None
    assert updated["qty"] == 5
    assert updated["touched_at"] is not None
    assert await update(conn, ITEM, first["id"], {"qty": 1}, where={"status": "open"}) is None
    changed = await update_where(conn, ITEM, {"status": "open"}, {"status": Ne("void")})
    assert {row["id"] for row in changed} == {first["id"], second["id"]}
    assert len(raw.statements) == 3  # no pre-read without hooks
    removed = await delete_where(conn, ITEM, {"code": In(["E2", "E3"])})
    assert {row["id"] for row in removed} == {second["id"], third["id"]}
    assert (await delete(conn, ITEM, first["id"]) or {})["code"] == "E1"


async def test_writes_never_touch_another_tenant(raw: _Counting, tenant: UUID) -> None:
    other = uuid.uuid4()
    mine = await insert(TenantConnection(raw, tenant), ITEM, {"code": "F"})
    theirs = await insert(TenantConnection(raw, other), ITEM, {"code": "F"})
    changed = await update_where(TenantConnection(raw, tenant), ITEM, {"qty": 9}, {"code": "F"})
    assert [row["id"] for row in changed] == [mine["id"]]
    assert await delete(TenantConnection(raw, tenant), ITEM, theirs["id"]) is None


async def test_tenant_mismatch_and_unknown_columns_are_refused(conn: TenantConnection) -> None:
    with pytest.raises(TenantScopeError):
        await insert(conn, ITEM, {"code": "G"}, tenant_id=uuid.uuid4())
    with pytest.raises(WriteError, match="set by the write layer"):
        await insert(conn, ITEM, {"code": "G", "tenant_id": conn.tenant_id})
    with pytest.raises(WriteError, match="no writable column"):
        await insert(conn, ITEM, {"code": "G", "secret": 1})
    with pytest.raises(WriteError, match="no writable column"):
        await update_where(conn, ITEM, {"qty": 1}, {"code; DROP TABLE x": 1})
    with pytest.raises(WriteError, match="invalid SQL identifier"):
        Table("t356.item", columns=('code"',))


async def test_tenant_table_needs_a_tenant(raw: _Counting) -> None:
    with pytest.raises(WriteError, match="tenant table"):
        await insert(raw, ITEM, {"code": "H"})


async def test_global_table_writes_without_a_tenant(raw: _Counting) -> None:
    await upsert(raw, SETTING, {"key": "k", "value": "1"}, conflict=["key"], update=["value"])
    row = await upsert(raw, SETTING, {"key": "k", "value": "2"}, conflict=["key"], update=["value"])
    assert row == {"key": "k", "value": "2"}


async def test_upsert_variants(conn: TenantConnection, raw: _Counting) -> None:
    await insert(conn, ITEM, {"code": "I1", "qty": 1, "tags": '{"a": 1}'})
    raw.statements.clear()
    rows = await upsert_many(
        conn,
        ITEM,
        [{"code": "I1", "qty": 4}, {"code": "I2", "qty": 7}],
        conflict=["code"],
        update={"qty": AddExcluded(), "tags": JsonbMerge({"b": 2})},
    )
    assert len(raw.statements) == 1
    by_code = {row["code"]: row for row in rows}
    assert by_code["I1"]["qty"] == 5
    assert by_code["I2"]["qty"] == 7
    assert '"b": 2' in by_code["I1"]["tags"]
    skipped = await upsert(conn, ITEM, {"code": "I1", "qty": 0}, conflict=["code"])
    assert skipped is None


async def test_casts_bind_typed_values(conn: TenantConnection) -> None:
    row = await insert(conn, ITEM, {"code": "J", "tags": Cast('{"x": true}', "jsonb")})
    assert row["tags"] == '{"x": true}'
    with pytest.raises(WriteError, match="unsupported cast"):
        Cast(1, "text; DROP")


async def test_expressions_are_checked_against_the_statement(conn: TenantConnection) -> None:
    with pytest.raises(WriteError, match="cannot be used in an insert"):
        await insert(conn, ITEM, {"code": "K", "qty": Increment()})
    with pytest.raises(WriteError, match="not a predicate"):
        await update_where(conn, ITEM, {"qty": 1}, {"qty": NOW})
    with pytest.raises(WriteError, match="at least one value"):
        await update_where(conn, ITEM, {}, {})


# ---------------------------------------------------------------------------
# Hooks
# ---------------------------------------------------------------------------
async def test_hooks_see_old_and_new_rows_for_insert(
    conn: TenantConnection, recorder: _Recorder
) -> None:
    row = await insert(conn, ITEM, {"code": "L", "qty": 3})
    (before,) = recorder.of("before")
    (after,) = recorder.of("after")
    assert before.op == "insert"
    assert before.tenant_id == conn.tenant_id
    assert before.changes == [RowChange(None, {"code": "L", "qty": 3})]
    assert after.changes == [RowChange(None, row)]
    assert after.connection is conn


async def test_hooks_see_old_and_new_rows_for_update(
    conn: TenantConnection, raw: _Counting, recorder: _Recorder
) -> None:
    row = await insert(conn, ITEM, {"code": "M", "qty": 1})
    recorder.events.clear()
    raw.statements.clear()
    updated = await update(conn, ITEM, row["id"], {"qty": 2, "status": "open"})
    # The lock the UPDATE itself takes: a foreign-key insert is not blocked.
    assert raw.statements[0].endswith("FOR NO KEY UPDATE")
    assert len(raw.statements) == 2
    (before,) = recorder.of("before")
    (after,) = recorder.of("after")
    assert before.changes[0].old == row
    assert before.changes[0].new == {**row, "qty": 2, "status": "open"}
    assert after.changes == [RowChange(row, updated)]


async def test_hooks_see_old_rows_for_delete(conn: TenantConnection, recorder: _Recorder) -> None:
    row = await insert(conn, ITEM, {"code": "N"})
    recorder.events.clear()
    await delete(conn, ITEM, row["id"])
    assert recorder.of("before")[0].changes == [RowChange(row, None)]
    assert recorder.of("after")[0].changes == [RowChange(row, None)]
    assert recorder.of("after")[0].op == "delete"


async def test_hooks_see_old_and_new_rows_for_upsert(
    conn: TenantConnection, recorder: _Recorder
) -> None:
    existing = await insert(conn, ITEM, {"code": "O1", "qty": 1})
    recorder.events.clear()
    rows = await upsert_many(
        conn,
        ITEM,
        [{"code": "O1", "qty": 2}, {"code": "O2", "qty": 3}],
        conflict=["code"],
        update=["qty"],
    )
    (before,) = recorder.of("before")
    (after,) = recorder.of("after")
    assert before.op == "upsert"
    assert before.changes == [
        RowChange(existing, {"code": "O1", "qty": 2}),
        RowChange(None, {"code": "O2", "qty": 3}),
    ]
    by_code = {row["code"]: row for row in rows}
    assert after.changes == [RowChange(existing, by_code["O1"]), RowChange(None, by_code["O2"])]


async def test_bulk_writes_fire_each_hook_once_with_the_batch(
    conn: TenantConnection, raw: _Counting, recorder: _Recorder
) -> None:
    rows = await insert_many(conn, ITEM, [{"code": f"P{i}"} for i in range(50)])
    assert len(raw.statements) == 1
    assert [len(event.changes) for event in recorder.events] == [50, 50]
    recorder.events.clear()
    raw.statements.clear()
    await update_where(conn, ITEM, {"status": "open"}, {"code": In([r["code"] for r in rows])})
    assert len(raw.statements) == 2  # one locked pre-read, one UPDATE
    assert [len(event.changes) for event in recorder.events] == [50, 50]
    assert all(c.old and c.new and c.old["id"] == c.new["id"] for c in recorder.events[1].changes)
    recorder.events.clear()
    await delete_where(conn, ITEM, {"status": "open"})
    assert [len(event.changes) for event in recorder.events] == [50, 50]


async def test_child_rows_fire_their_own_hooks(conn: TenantConnection, recorder: _Recorder) -> None:
    parent = await insert(conn, ITEM, {"code": "Q"})
    recorder.events.clear()
    lines = await insert_many(
        conn, LINE, [{"parent_id": parent["id"], "idx": i, "note": f"n{i}"} for i in range(3)]
    )
    assert [(event.table, event.when) for event in recorder.events] == [
        ("t356.item_line", "before"),
        ("t356.item_line", "after"),
    ]
    assert recorder.of("after")[0].changes == [RowChange(None, line) for line in lines]


async def test_before_hook_may_adjust_inserted_values(conn: TenantConnection) -> None:
    async def default_status(event: WriteEvent) -> None:
        for change in event.changes:
            assert change.new is not None
            change.new.setdefault("status", "stamped")

    registration = write_hooks.register(ITEM, default_status, when="before")
    try:
        row = await insert(conn, ITEM, {"code": "R"})
    finally:
        registration.remove()
    assert row["status"] == "stamped"


async def test_a_raising_before_hook_rolls_the_transaction_back(schema: None) -> None:
    tenant = uuid.uuid4()
    connection = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    hooks = _Recorder(LINE, fail_before=True)
    try:
        conn = TenantConnection(connection, tenant)

        async def parent_then_child() -> None:
            async with connection.transaction():
                parent = await insert(conn, ITEM, {"code": "S"})
                await insert(conn, LINE, {"parent_id": parent["id"]})

        with pytest.raises(RuntimeError, match="refused"):
            await parent_then_child()
        assert [event.when for event in hooks.events] == ["before"]
        count = await conn.fetchval(
            "SELECT count(*) FROM t356.item WHERE tenant_id = $1", conn.tenant_id
        )
        assert count == 0
    finally:
        hooks.remove()
        await connection.close()


async def test_no_hooks_means_no_pre_read(conn: TenantConnection, raw: _Counting) -> None:
    row = await insert(conn, ITEM, {"code": "T"})
    raw.statements.clear()
    await update(conn, ITEM, row["id"], {"qty": 1})
    await delete(conn, ITEM, row["id"])
    assert [statement.split()[0] for statement in raw.statements] == ["UPDATE", "DELETE"]


# ---------------------------------------------------------------------------
# The escape hatch
# ---------------------------------------------------------------------------
async def test_raw_write_runs_as_is_without_hooks(conn: TenantConnection, raw: _Counting) -> None:
    await insert_many(conn, ITEM, [{"code": "U1"}, {"code": "U2"}])
    raw.statements.clear()
    rows = await raw_write(
        conn,
        ITEM,
        "INSERT INTO t356.item (tenant_id, code, qty)"
        " SELECT tenant_id, code || '-copy', qty FROM t356.item WHERE tenant_id = $1",
        conn.tenant_id,
        op="insert",
    )
    assert rows == []
    assert len(raw.statements) == 1


async def test_raw_write_fires_hooks_with_returning_and_pre_read(
    conn: TenantConnection, raw: _Counting, recorder: _Recorder
) -> None:
    first, _ = await insert_many(conn, ITEM, [{"code": "V1"}, {"code": "V2", "status": "open"}])
    recorder.events.clear()
    with pytest.raises(WriteError, match="RETURNING"):
        await raw_write(
            conn,
            ITEM,
            "DELETE FROM t356.item WHERE tenant_id = $1 AND status = 'draft'",
            conn.tenant_id,
            op="delete",
            pre_read={"status": "draft"},
        )
    with pytest.raises(WriteError, match="pre_read"):
        await raw_write(
            conn,
            ITEM,
            "DELETE FROM t356.item WHERE tenant_id = $1 AND status = 'draft' RETURNING *",
            conn.tenant_id,
            op="delete",
        )
    rows = await raw_write(
        conn,
        ITEM,
        "UPDATE t356.item SET qty = qty + 1 WHERE tenant_id = $1 AND status = 'draft' RETURNING *",
        conn.tenant_id,
        op="update",
        pre_read={"status": "draft"},
    )
    assert [row["id"] for row in rows] == [first["id"]]
    before, after = recorder.events
    assert before.raw
    assert before.changes == [RowChange(first, None)]
    assert after.changes == [RowChange(first, rows[0])]


async def test_raw_write_is_tenant_guarded(conn: TenantConnection) -> None:
    with pytest.raises(TenantScopeError):
        await raw_write(conn, ITEM, "DELETE FROM t356.item WHERE code = 'x'", op="delete")


async def test_column_values_and_comparisons(conn: TenantConnection) -> None:
    first, second = await insert_many(
        conn, ASSET, [{"kind": "a", "total": 3, "done": 1}, {"kind": "b", "total": 2, "done": 2}]
    )
    unfinished = await update_where(
        conn, ASSET, {"done": Column("total")}, {"done": Lt(Column("total"))}
    )
    assert [(row["id"], row["done"]) for row in unfinished] == [(first["id"], 3)]
    assert (
        await update(conn, ASSET, second["id"], {"done": 0}, where={"done": Ne(Column("total"))})
        is None
    )
    with pytest.raises(WriteError, match="no writable column"):
        await update_where(conn, ASSET, {"done": Column("secret")}, {})


async def test_append_now_plus_and_like(conn: TenantConnection) -> None:
    row = await insert(
        conn, ASSET, {"kind": "theme/company/1", "expires_at": NowPlus(timedelta(days=7))}
    )
    assert row["expires_at"] is not None
    await update(conn, ASSET, row["id"], {"log": Append("one;")})
    logged = await update(conn, ASSET, row["id"], {"log": Append("two;")})
    assert logged is not None
    assert logged["log"] == "one;two;"
    matched = await update_where(conn, ASSET, {"path": "x"}, {"kind": Like("theme/company/%")})
    assert [r["id"] for r in matched] == [row["id"]]


async def test_upsert_on_a_partial_unique_index(conn: TenantConnection) -> None:
    hooks = _Recorder(ASSET)
    try:
        company = uuid.uuid4()
        first = await upsert(
            conn,
            ASSET,
            {"kind": "logo", "path": "a"},
            conflict=["kind"],
            update=["path"],
            conflict_where={"company_id": None},
        )
        await insert(conn, ASSET, {"kind": "logo", "company_id": company, "path": "c"})
        second = await upsert(
            conn,
            ASSET,
            {"kind": "logo", "path": "b"},
            conflict=["kind"],
            update=["path"],
            conflict_where={"company_id": None},
        )
        assert first is not None
        assert second is not None
        assert second["id"] == first["id"]
        assert second["path"] == "b"
        before = [e for e in hooks.events if e.when == "before" and e.op == "upsert"][-1]
        assert before.changes[0].old is not None
        assert before.changes[0].old["path"] == "a"
    finally:
        hooks.remove()
    with pytest.raises(WriteError, match="index predicate"):
        await upsert(conn, ASSET, {"kind": "x"}, conflict=["kind"], conflict_where={"total": Lt(1)})


# ---------------------------------------------------------------------------
# Raw inserts and upserts fire before hooks too (round 2, item 1)
# ---------------------------------------------------------------------------
_COPY_ITEMS = (
    "INSERT INTO t356.item (tenant_id, code, qty)"
    " SELECT tenant_id, code || '-copy', qty FROM t356.item WHERE tenant_id = $1 RETURNING *"
)


async def test_raw_insert_fires_before_and_after_hooks_with_the_inserted_rows(
    conn: TenantConnection, recorder: _Recorder
) -> None:
    await insert_many(conn, ITEM, [{"code": "W1"}, {"code": "W2"}])
    recorder.events.clear()
    rows = await raw_write(conn, ITEM, _COPY_ITEMS, conn.tenant_id, op="insert")
    assert sorted(row["code"] for row in rows) == ["W1-copy", "W2-copy"]
    before, after = recorder.events
    assert (before.when, before.op, before.raw) == ("before", "insert", True)
    assert before.changes == [RowChange(None, row) for row in rows]
    assert after.changes == [RowChange(None, row) for row in rows]


async def test_a_raising_before_hook_undoes_a_raw_insert_even_when_caught(
    conn: TenantConnection,
) -> None:
    await insert(conn, ITEM, {"code": "X1"})
    hooks = _Recorder(ITEM, fail_before=True)
    try:
        with pytest.raises(RuntimeError, match="refused"):
            await raw_write(conn, ITEM, _COPY_ITEMS, conn.tenant_id, op="insert")
    finally:
        hooks.remove()
    codes = await conn.fetch("SELECT code FROM t356.item WHERE tenant_id = $1", conn.tenant_id)
    assert [row["code"] for row in codes] == ["X1"]


async def test_raw_upsert_pairs_pre_read_rows_with_the_returned_rows(
    conn: TenantConnection, recorder: _Recorder
) -> None:
    existing = await insert(conn, ITEM, {"code": "Y1", "qty": 1})
    recorder.events.clear()
    rows = await raw_write(
        conn,
        ITEM,
        "INSERT INTO t356.item (tenant_id, code, qty) VALUES ($1, 'Y1', 5), ($1, 'Y2', 7)"
        " ON CONFLICT (tenant_id, code) DO UPDATE SET qty = EXCLUDED.qty RETURNING *",
        conn.tenant_id,
        op="upsert",
        pre_read={"code": In(["Y1", "Y2"])},
    )
    by_code = {row["code"]: row for row in rows}
    before, after = recorder.events
    assert before.when == "before"
    expected = [
        RowChange(existing if row["code"] == "Y1" else None, row)
        for row in rows  # the returned rows, in statement order
    ]
    assert before.changes == expected
    assert after.changes == expected
    assert by_code["Y1"]["qty"] == 5


async def test_a_raising_before_hook_undoes_a_raw_upsert(conn: TenantConnection) -> None:
    hooks = _Recorder(ITEM, fail_before=True)
    try:
        with pytest.raises(RuntimeError, match="refused"):
            await raw_write(
                conn,
                ITEM,
                "INSERT INTO t356.item (tenant_id, code) VALUES ($1, 'Z1')"
                " ON CONFLICT (tenant_id, code) DO NOTHING RETURNING *",
                conn.tenant_id,
                op="upsert",
                pre_read={"code": "Z1"},
            )
    finally:
        hooks.remove()
    count = await conn.fetchval(
        "SELECT count(*) FROM t356.item WHERE tenant_id = $1", conn.tenant_id
    )
    assert count == 0


# ---------------------------------------------------------------------------
# Before hooks may add assignments (item 5)
# ---------------------------------------------------------------------------
@pytest.fixture
def stamping() -> Iterator[list[frozenset[str]]]:
    """A before hook that bumps ``version`` and stamps ``modified_at`` on every update."""
    seen: list[frozenset[str]] = []

    async def stamp(event: WriteEvent) -> None:
        if event.op in ("update", "upsert"):
            seen.append(event.assigned)
            event.assignments["version"] = Increment(1)
            event.assignments["modified_at"] = NOW

    registration = write_hooks.register(ITEM, stamp, when="before")
    try:
        yield seen
    finally:
        registration.remove()


async def test_a_before_update_hook_adds_assignments(
    conn: TenantConnection, stamping: list[frozenset[str]]
) -> None:
    row = await insert(conn, ITEM, {"code": "AA"})
    updated = await update(conn, ITEM, row["id"], {"status": "open"})
    assert updated is not None
    assert stamping == [frozenset({"status"})]
    assert (updated["status"], updated["version"]) == ("open", 1)
    assert updated["modified_at"] is not None


async def test_a_before_upsert_hook_adds_do_update_assignments(
    conn: TenantConnection, stamping: list[frozenset[str]]
) -> None:
    await insert(conn, ITEM, {"code": "AB", "qty": 1})
    row = await upsert(conn, ITEM, {"code": "AB", "qty": 2}, conflict=["code"], update=["qty"])
    assert row is not None
    assert (row["qty"], row["version"]) == (2, 1)
    assert row["modified_at"] is not None


async def test_hook_assignments_are_checked_again(conn: TenantConnection) -> None:
    async def smuggle(event: WriteEvent) -> None:
        event.assignments["tenant_id"] = uuid.uuid4()

    row = await insert(conn, ITEM, {"code": "AC"})
    registration = write_hooks.register(ITEM, smuggle, when="before")
    try:
        with pytest.raises(WriteError, match="set by the write layer"):
            await update(conn, ITEM, row["id"], {"status": "open"})
    finally:
        registration.remove()


# ---------------------------------------------------------------------------
# Hooks never get an unscoped connection (item 6)
# ---------------------------------------------------------------------------
async def test_hooks_get_a_tenant_connection_for_a_plain_one(raw: _Counting, tenant: UUID) -> None:
    hooks = _Recorder(ITEM)
    seen: list[WriteEvent] = []

    async def record(event: WriteEvent) -> None:
        seen.append(event)

    registration = write_hooks.register(SETTING, record, when="after")
    try:
        await insert(raw, ITEM, {"code": "AD"}, tenant_id=tenant)
        await upsert(raw, SETTING, {"key": "k356", "value": "v"}, conflict=["key"])
    finally:
        hooks.remove()
        registration.remove()
    for event in hooks.events:
        assert isinstance(event.connection, TenantConnection)
        assert event.connection.tenant_id == tenant
        assert event.connection.unscoped is raw
    (global_event,) = seen
    assert global_event.connection is raw
    assert global_event.tenant_id is None


# ---------------------------------------------------------------------------
# Module hooks run only for tenants with the module enabled (item 7)
# ---------------------------------------------------------------------------
async def test_module_hooks_follow_the_tenants_enabled_modules(raw: _Counting) -> None:
    with_module, without = uuid.uuid4(), uuid.uuid4()
    for tenant_id in (with_module, without):
        await raw.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'T', $2)",
            tenant_id,
            f"t356-{tenant_id.hex[:12]}",
        )
    await raw.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 't356mod', 'enabled')",
        with_module,
    )
    calls: list[tuple[str, UUID | None]] = []

    async def module_hook(event: WriteEvent) -> None:
        calls.append(("module", event.tenant_id))

    async def kernel_hook(event: WriteEvent) -> None:
        calls.append(("kernel", event.tenant_id))

    registrations = [
        write_hooks.register(ITEM, module_hook, when="after", module="t356mod"),
        write_hooks.register(ITEM, kernel_hook, when="after"),
    ]
    scoped = TenantConnection(raw, with_module)
    try:
        await insert(scoped, ITEM, {"code": "AE"})
        await insert(TenantConnection(raw, without), ITEM, {"code": "AE"})
        raw.statements.clear()
        await insert(scoped, ITEM, {"code": "AF"})
        assert len(raw.statements) == 1  # enablement is memoized for the transaction
    finally:
        for registration in registrations:
            registration.remove()
    assert calls == [
        ("module", with_module),
        ("kernel", with_module),
        ("kernel", without),
        ("module", with_module),
        ("kernel", with_module),
    ]


async def test_kernel_hooks_load_no_enablement(conn: TenantConnection, raw: _Counting) -> None:
    hooks = _Recorder(ITEM)
    try:
        await insert(conn, ITEM, {"code": "AG"})
    finally:
        hooks.remove()
    assert len(raw.statements) == 1


# ---------------------------------------------------------------------------
# Coalesce, NOW in predicates, NowMinus (item 9)
# ---------------------------------------------------------------------------
async def test_coalesce_keeps_a_value_and_fills_a_null(conn: TenantConnection) -> None:
    row = await insert(conn, ITEM, {"code": "AH"})
    first = await update(conn, ITEM, row["id"], {"touched_at": Coalesce(NOW), "qty": Coalesce(4)})
    assert first is not None
    assert first["touched_at"] is not None
    assert first["qty"] == 0  # qty defaults to 0, so COALESCE keeps it
    second = await update(conn, ITEM, row["id"], {"touched_at": Coalesce(NOW)})
    assert second is not None
    assert second["touched_at"] == first["touched_at"]


async def test_now_and_relative_times_in_predicates(conn: TenantConnection) -> None:
    old, fresh = await insert_many(
        conn,
        ASSET,
        [
            {"kind": "old", "expires_at": NowMinus(timedelta(days=2))},
            {"kind": "fresh", "expires_at": NowPlus(timedelta(days=2))},
        ],
    )
    assert old["expires_at"] < fresh["expires_at"]
    expired = await delete_where(conn, ASSET, {"expires_at": Lt(NOW)})
    assert [row["kind"] for row in expired] == ["old"]
    soon = await update_where(
        conn, ASSET, {"log": "soon"}, {"expires_at": Lt(NowPlus(timedelta(days=3)))}
    )
    assert [row["kind"] for row in soon] == ["fresh"]
    assert await delete_where(conn, ASSET, {"expires_at": Lt(NowMinus(timedelta(days=1)))}) == []


# ---------------------------------------------------------------------------
# Upserts without the tenant in the key, untargeted DO NOTHING, InRows (item 11)
# ---------------------------------------------------------------------------
async def test_an_upsert_without_the_tenant_in_the_key_cannot_cross_tenants(
    raw: _Counting, tenant: UUID
) -> None:
    other = uuid.uuid4()
    theirs = await insert(TenantConnection(raw, other), DELIVERY, {"event_id": "e1", "status": "b"})
    mine = TenantConnection(raw, tenant)
    raw.statements.clear()
    updated = await upsert(
        mine,
        DELIVERY,
        {"event_id": "e1", "status": "a"},
        conflict=["event_id"],
        update=["status"],
        tenant_in_conflict=False,
    )
    assert updated is None
    assert raw.statements[-1].endswith('WHERE "t356"."delivery"."tenant_id" = $4 RETURNING *')
    skipped = await upsert(
        mine, DELIVERY, {"event_id": "e1"}, conflict=["event_id"], tenant_in_conflict=False
    )
    assert skipped is None
    stored = await raw.fetch("SELECT * FROM t356.delivery WHERE event_id = 'e1'")
    assert [dict(row) for row in stored] == [theirs]
    own = await upsert(
        mine,
        DELIVERY,
        {"event_id": "e2", "status": "a"},
        conflict=["event_id"],
        update=["status"],
        tenant_in_conflict=False,
    )
    again = await upsert(
        mine,
        DELIVERY,
        {"event_id": "e2", "status": "c"},
        conflict=["event_id"],
        update=["status"],
        tenant_in_conflict=False,
    )
    assert own is not None
    assert again is not None
    assert (again["id"], again["status"]) == (own["id"], "c")
    with pytest.raises(WriteError, match="tenant_in_conflict"):
        await upsert(
            mine,
            DELIVERY,
            {"event_id": "e3"},
            conflict=["tenant_id", "event_id"],
            tenant_in_conflict=False,
        )


async def test_an_untargeted_upsert_skips_any_conflict(
    conn: TenantConnection, raw: _Counting
) -> None:
    await insert(conn, ITEM, {"code": "AI"})
    raw.statements.clear()
    rows = await upsert_many(conn, ITEM, [{"code": "AI"}, {"code": "AJ"}], conflict=None)
    assert [row["code"] for row in rows] == ["AJ"]
    assert raw.statements[-1].endswith("ON CONFLICT DO NOTHING RETURNING *")
    with pytest.raises(WriteError, match="untargeted"):
        await upsert(conn, ITEM, {"code": "AK"}, conflict=None, update=["qty"])


async def test_in_rows_matches_composite_keys(conn: TenantConnection) -> None:
    await insert_many(
        conn,
        ITEM,
        [
            {"code": "AL", "status": "open"},
            {"code": "AM", "status": "open"},
            {"code": "AN", "status": "void"},
        ],
    )
    pairs = InRows([("AL", "open"), ("AN", "open"), ("AM", None)])
    changed = await update_where(conn, ITEM, {"qty": 3}, {("code", "status"): pairs})
    assert [row["code"] for row in changed] == ["AL"]
    assert await delete_where(conn, ITEM, {("code", "status"): InRows([])}) == []
    removed = await delete_where(conn, ITEM, {("code", "status"): InRows([("AN", "void")])})
    assert [row["code"] for row in removed] == ["AN"]
    with pytest.raises(WriteError, match="InRows"):
        await delete_where(conn, ITEM, {"code": InRows([("AL",)])})
    with pytest.raises(WriteError, match="takes InRows"):
        await delete_where(conn, ITEM, {("code", "status"): "x"})
    with pytest.raises(WriteError, match="2 columns"):
        await delete_where(conn, ITEM, {("code", "status"): InRows([("AL",)])})


async def test_raw_pre_read_takes_in_rows(conn: TenantConnection, recorder: _Recorder) -> None:
    row = await insert(conn, ITEM, {"code": "AO", "status": "open"})
    recorder.events.clear()
    await raw_write(
        conn,
        ITEM,
        "DELETE FROM t356.item WHERE tenant_id = $1 AND code = 'AO' RETURNING *",
        conn.tenant_id,
        op="delete",
        pre_read={("code", "status"): InRows([("AO", "open")])},
    )
    assert recorder.of("before")[0].changes == [RowChange(row, None)]


# ---------------------------------------------------------------------------
# Pre-reads, empty matches and other tenants' rows (item 14)
# ---------------------------------------------------------------------------
async def test_the_upsert_pre_read_locks_the_conflicting_rows(
    conn: TenantConnection, raw: _Counting, recorder: _Recorder
) -> None:
    await insert(conn, ITEM, {"code": "AP"})
    raw.statements.clear()
    await upsert(conn, ITEM, {"code": "AP", "qty": 1}, conflict=["code"], update=["qty"])
    pre_read, statement = raw.statements
    assert pre_read.startswith('SELECT * FROM "t356"."item"')
    assert pre_read.endswith("FOR NO KEY UPDATE")
    assert statement.startswith('INSERT INTO "t356"."item"')


async def test_writes_matching_no_row_fire_no_hooks(
    conn: TenantConnection, recorder: _Recorder
) -> None:
    assert await update_where(conn, ITEM, {"qty": 1}, {"code": "nope"}) == []
    assert await delete_where(conn, ITEM, {"code": "nope"}) == []
    assert recorder.events == []


async def test_delete_and_upsert_leave_another_tenants_rows_alone(
    raw: _Counting, tenant: UUID
) -> None:
    other = uuid.uuid4()
    theirs = await insert(TenantConnection(raw, other), ITEM, {"code": "AQ", "qty": 9})
    mine = TenantConnection(raw, tenant)
    assert await delete_where(mine, ITEM, {"code": "AQ"}) == []
    row = await upsert(mine, ITEM, {"code": "AQ", "qty": 1}, conflict=["code"], update=["qty"])
    assert row is not None
    assert row["id"] != theirs["id"]
    stored = await raw.fetchrow("SELECT * FROM t356.item WHERE id = $1", theirs["id"])
    assert dict(stored) == theirs


# ---------------------------------------------------------------------------
# Cross-tenant raw writes (raw_write(all_tenants=True))
# ---------------------------------------------------------------------------
async def test_raw_write_across_tenants_fires_hooks_once_per_tenant(raw: _Counting) -> None:
    first, second, untouched = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for tenant_id in (first, second):
        await insert_many(
            raw, ITEM, [{"code": "AX", "qty": 1}, {"code": "AY", "qty": 2}], tenant_id=tenant_id
        )
    await insert(raw, ITEM, {"code": "AX", "status": "void"}, tenant_id=untouched)
    hooks = _Recorder(ITEM)
    try:
        rows = await raw_write(
            raw,
            ITEM,
            "UPDATE t356.item SET status = 'open' WHERE status = 'draft' RETURNING *",
            op="update",
            pre_read={"status": "draft"},
            all_tenants=True,
        )
    finally:
        hooks.remove()
    assert len(rows) == 4
    for when in ("before", "after"):
        events = hooks.of(when)
        assert sorted(str(event.tenant_id) for event in events) == sorted([str(first), str(second)])
        for event in events:
            assert event.raw
            assert isinstance(event.connection, TenantConnection)
            assert event.connection.tenant_id == event.tenant_id
            assert event.connection.unscoped is raw
            assert {change.old["tenant_id"] for change in event.changes if change.old} == {
                event.tenant_id
            }
            assert sorted(change.old["code"] for change in event.changes if change.old) == [
                "AX",
                "AY",
            ]
    for event in hooks.of("after"):
        assert {change.new["status"] for change in event.changes if change.new} == {"open"}


async def test_raw_write_across_tenants_follows_each_tenants_modules(raw: _Counting) -> None:
    with_module, without = uuid.uuid4(), uuid.uuid4()
    for tenant_id in (with_module, without):
        await raw.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'T', $2)",
            tenant_id,
            f"t356-{tenant_id.hex[:12]}",
        )
        await insert(raw, ITEM, {"code": "AZ"}, tenant_id=tenant_id)
    await raw.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 't356mod', 'enabled')",
        with_module,
    )
    seen: list[UUID | None] = []

    async def module_hook(event: WriteEvent) -> None:
        seen.append(event.tenant_id)

    registration = write_hooks.register(ITEM, module_hook, when="after", module="t356mod")
    try:
        deleted = await raw_write(
            raw,
            ITEM,
            "DELETE FROM t356.item WHERE code = 'AZ' RETURNING *",
            op="delete",
            pre_read={"code": "AZ"},
            all_tenants=True,
        )
    finally:
        registration.remove()
    assert len(deleted) == 2
    assert seen == [with_module]


def _enablement_query_count(raw: _Counting) -> int:
    return sum(
        statement.startswith("SELECT module FROM meta.tenant_module WHERE tenant_id")
        for statement in raw.statements
    )


async def test_raw_write_across_tenants_reads_each_tenants_modules_once_for_both_phases(
    raw: _Counting,
) -> None:
    """A statement that disables the hook's own module still fires its after hooks."""
    tenants = [await _new_tenant(raw) for _ in range(2)]
    for tenant_id in tenants:
        await raw.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 't356mod', 'enabled')",
            tenant_id,
        )
    seen: list[tuple[str, UUID | None]] = []

    async def module_hook(event: WriteEvent) -> None:
        seen.append((event.when, event.tenant_id))

    registrations = [
        write_hooks.register(TENANT_MODULE, module_hook, when=when, module="t356mod")
        for when in ("before", "after")
    ]
    raw.statements.clear()
    try:
        rows = await raw_write(
            raw,
            TENANT_MODULE,
            "UPDATE meta.tenant_module SET state = 'disabled'"
            " WHERE module = 't356mod' AND state = 'enabled' RETURNING *",
            op="update",
            pre_read={"module": "t356mod", "state": "enabled"},
            all_tenants=True,
        )
    finally:
        for registration in registrations:
            registration.remove()
    assert {row["state"] for row in rows} == {"disabled"}
    assert sorted(seen, key=str) == sorted(
        [(when, tenant_id) for when in ("before", "after") for tenant_id in tenants], key=str
    )
    assert _enablement_query_count(raw) == len(tenants)  # once per tenant, not per phase


async def test_raw_write_across_tenants_is_refused_where_it_cannot_apply(
    conn: TenantConnection, raw: _Counting, tenant: UUID
) -> None:
    statement = "UPDATE t356.item SET status = 'x' RETURNING *"
    with pytest.raises(TenantScopeError):
        await raw_write(conn, ITEM, statement, op="update", pre_read={}, all_tenants=True)
    with pytest.raises(WriteError, match="no tenant column"):
        await raw_write(
            raw, SETTING, "UPDATE queue.t356_setting SET value = 'x'", op="update", all_tenants=True
        )
    with pytest.raises(WriteError, match="no tenant_id"):
        await raw_write(
            raw, ITEM, statement, op="update", pre_read={}, tenant_id=tenant, all_tenants=True
        )
    hooks = _Recorder(ITEM)
    try:
        with pytest.raises(WriteError, match="pre_read"):
            await raw_write(raw, ITEM, statement, op="update", all_tenants=True)
    finally:
        hooks.remove()


async def test_the_counting_wrapper_counts_every_statement(raw: _Counting) -> None:
    await raw.execute("SELECT 1")
    await raw.executemany("SELECT $1::int", [(1,), (2,)])
    assert raw.statements == ["SELECT 1", "SELECT $1::int"]


# ---------------------------------------------------------------------------
# Module enablement: read in the caller's transaction, memoized per transaction
# ---------------------------------------------------------------------------
async def _new_tenant(connection: Any) -> UUID:
    tenant_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'T', $2)",
        tenant_id,
        f"t356-{tenant_id.hex[:12]}",
    )
    return tenant_id


def _enable(module: str) -> EnablePlan:
    return EnablePlan(to_enable=(module,), already_enabled=())


def _disable(module: str) -> DisablePlan:
    return DisablePlan(target=module, to_disable=(module,), unaffected=())


class _ModuleHook:
    """An after hook on ``ITEM`` owned by ``t356mod`` that records its tenants."""

    def __init__(self) -> None:
        self.fired: list[UUID | None] = []
        self._registration = write_hooks.register(ITEM, self._hook, when="after", module="t356mod")

    async def _hook(self, event: WriteEvent) -> None:
        self.fired.append(event.tenant_id)

    def remove(self) -> None:
        self._registration.remove()


def _enablement_reads(raw: _Counting) -> int:
    return sum("meta.tenant_module" in statement for statement in raw.statements)


async def test_enabling_in_the_same_transaction_runs_the_module_hook_at_once(
    raw: _Counting,
) -> None:
    tenant_id = await _new_tenant(raw)
    await raw.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 't356mod', 'disabled')",
        tenant_id,
    )
    scoped = TenantConnection(raw, tenant_id)
    hook = _ModuleHook()
    try:
        await insert(scoped, ITEM, {"code": "EN1"})  # warms the memo: disabled
        assert hook.fired == []
        assert scoped.enabled_modules_memo == frozenset()
        await apply_enable_plan(scoped, tenant_id=tenant_id, plan=_enable("t356mod"), modules={})
        assert scoped.enabled_modules_memo is None  # dropped by the enable
        await insert(scoped, ITEM, {"code": "EN2"})
        raw.statements.clear()
        await insert(scoped, ITEM, {"code": "EN3"})
    finally:
        hook.remove()
    assert hook.fired == [tenant_id, tenant_id]
    assert _enablement_reads(raw) == 0  # memoized for the rest of the transaction


async def test_disabling_in_the_same_transaction_stops_the_module_hook(raw: _Counting) -> None:
    tenant_id = await _new_tenant(raw)
    scoped = TenantConnection(raw, tenant_id)
    hook = _ModuleHook()
    try:
        await apply_enable_plan(scoped, tenant_id=tenant_id, plan=_enable("t356mod"), modules={})
        await insert(scoped, ITEM, {"code": "DS1"})
        await apply_disable_plan(scoped, tenant_id=tenant_id, plan=_disable("t356mod"))
        await insert(scoped, ITEM, {"code": "DS2"})
    finally:
        hook.remove()
    assert hook.fired == [tenant_id]


@pytest_asyncio.fixture
async def committed_tenant(schema: None) -> AsyncIterator[UUID]:
    """A committed tenant (the enablement changes below commit too)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        tenant_id = await _new_tenant(admin)
        yield tenant_id
    finally:
        await admin.execute("DELETE FROM t356.item WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await admin.close()


async def _write_in_new_transaction(
    connection: asyncpg.Connection, tenant_id: UUID, code: str
) -> None:
    async with connection.transaction():
        await insert(TenantConnection(connection, tenant_id), ITEM, {"code": code})


async def test_enablement_committed_elsewhere_counts_in_the_next_transaction(
    committed_tenant: UUID,
) -> None:
    tenant_id = committed_tenant
    writer = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    other = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    hook = _ModuleHook()
    try:
        await _write_in_new_transaction(writer, tenant_id, "CE1")  # disabled: skipped
        await apply_enable_plan(other, tenant_id=tenant_id, plan=_enable("t356mod"), modules={})
        await _write_in_new_transaction(writer, tenant_id, "CE2")
        assert hook.fired == [tenant_id]  # no process-wide cache keeps the old answer
        await apply_disable_plan(other, tenant_id=tenant_id, plan=_disable("t356mod"))
        await _write_in_new_transaction(writer, tenant_id, "CE3")
        assert hook.fired == [tenant_id]  # disabled: the hook stops at once
    finally:
        hook.remove()
        await writer.close()
        await other.close()


async def test_no_enablement_read_when_no_module_hook_watches_the_table(
    conn: TenantConnection, raw: _Counting
) -> None:
    kernel = _Recorder(ITEM)
    elsewhere = write_hooks.register(LINE, kernel._hook, when="after", module="t356mod")
    try:
        await insert(conn, ITEM, {"code": "NE1"})
        await update_where(conn, ITEM, {"qty": 1}, {"code": "NE1"})
        await delete_where(conn, ITEM, {"code": "NE1"})
    finally:
        kernel.remove()
        elsewhere.remove()
    assert raw.statements
    assert _enablement_reads(raw) == 0
    assert conn.enabled_modules_memo is None


async def _enable_write_and_undo(scoped: TenantConnection, tenant_id: UUID) -> None:
    """Enable the module and write in a savepoint, then raise to roll it back."""
    async with scoped.transaction():
        await apply_enable_plan(scoped, tenant_id=tenant_id, plan=_enable("t356mod"), modules={})
        await insert(scoped, ITEM, {"code": "RB1"})  # fires: enabled in this savepoint
        assert scoped.enabled_modules_memo == frozenset({"t356mod"})
        raise RuntimeError("undo")


async def test_a_rolled_back_savepoint_forgets_the_enablement_memo(raw: _Counting) -> None:
    tenant_id = await _new_tenant(raw)
    scoped = TenantConnection(raw, tenant_id)
    hook = _ModuleHook()
    try:
        async with scoped.transaction():  # a savepoint that commits keeps the memo
            await insert(scoped, ITEM, {"code": "RB0"})
        assert scoped.enabled_modules_memo == frozenset()
        with pytest.raises(RuntimeError, match="undo"):
            await _enable_write_and_undo(scoped, tenant_id)
        assert scoped.enabled_modules_memo is None  # the rollback undid the enable
        await insert(scoped, ITEM, {"code": "RB2"})  # the database says disabled
    finally:
        hook.remove()
    assert hook.fired == [tenant_id]


async def test_the_memo_is_dropped_by_an_explicit_rollback_too(raw: _Counting) -> None:
    tenant_id = await _new_tenant(raw)
    scoped = TenantConnection(raw, tenant_id)
    hook = _ModuleHook()
    try:
        savepoint = scoped.transaction()
        await savepoint.start()
        await apply_enable_plan(scoped, tenant_id=tenant_id, plan=_enable("t356mod"), modules={})
        await insert(scoped, ITEM, {"code": "XR1"})
        await savepoint.rollback()
        assert scoped.enabled_modules_memo is None
        await insert(scoped, ITEM, {"code": "XR2"})
    finally:
        hook.remove()
    assert hook.fired == [tenant_id]


async def test_a_second_wrapper_keeps_its_own_enablement_memo(raw: _Counting) -> None:
    """One wrapper per transaction is a convention: memos are not shared between wrappers."""
    tenant_id = await _new_tenant(raw)
    first, second = TenantConnection(raw, tenant_id), TenantConnection(raw, tenant_id)
    hook = _ModuleHook()
    try:
        await insert(first, ITEM, {"code": "SW1"})  # the first wrapper memoizes: disabled
        await apply_enable_plan(second, tenant_id=tenant_id, plan=_enable("t356mod"), modules={})
        await insert(first, ITEM, {"code": "SW2"})
        assert hook.fired == []  # stale: documented on TenantConnection
        first.forget_enabled_modules()  # what the owner of the first wrapper does
        await insert(first, ITEM, {"code": "SW3"})
    finally:
        hook.remove()
    assert hook.fired == [tenant_id]


# ---------------------------------------------------------------------------
# A raising hook undoes the write even when the caller catches the error
# ---------------------------------------------------------------------------
async def _refuse(event: WriteEvent) -> None:
    raise RuntimeError("refused by the after hook")


async def _items(conn: TenantConnection) -> list[tuple[str, int]]:
    rows = await conn.fetch(
        "SELECT code, qty FROM t356.item WHERE tenant_id = $1 ORDER BY code", conn.tenant_id
    )
    return [(str(row["code"]), int(row["qty"])) for row in rows]


@pytest.mark.parametrize("when", ["before", "after"])
async def test_a_caught_hook_error_leaves_the_pre_write_state(
    conn: TenantConnection, raw: _Counting, when: WriteWhen
) -> None:
    await insert_many(conn, ITEM, [{"code": "CA", "qty": 1}, {"code": "CB", "qty": 2}])
    before = await _items(conn)
    registration = write_hooks.register(ITEM, _refuse, when=when)
    writes: list[Callable[[], Awaitable[Any]]] = [
        lambda: insert(conn, ITEM, {"code": "CC", "qty": 3}),
        lambda: update_where(conn, ITEM, {"qty": 9}, {"code": "CA"}),
        lambda: delete_where(conn, ITEM, {"code": "CB"}),
        lambda: upsert(conn, ITEM, {"code": "CA", "qty": 7}, conflict=["code"], update=["qty"]),
        lambda: upsert(conn, ITEM, {"code": "CD", "qty": 4}, conflict=["code"], update=["qty"]),
        lambda: raw_write(
            conn,
            ITEM,
            "UPDATE t356.item SET qty = 9 WHERE tenant_id = $1 AND code = 'CA' RETURNING *",
            conn.tenant_id,
            op="update",
            pre_read={"code": "CA"},
        ),
        lambda: raw_write(
            conn,
            ITEM,
            "DELETE FROM t356.item WHERE tenant_id = $1 AND code = 'CB' RETURNING *",
            conn.tenant_id,
            op="delete",
            pre_read={"code": "CB"},
        ),
        # Across every tenant (a plain connection): one savepoint around the
        # pre-read, the statement and the hooks.
        lambda: raw_write(
            raw,
            ITEM,
            "UPDATE t356.item SET qty = 9 WHERE code = 'CA' RETURNING *",
            op="update",
            pre_read={"code": "CA"},
            all_tenants=True,
        ),
        lambda: raw_write(
            raw,
            ITEM,
            "DELETE FROM t356.item WHERE code = 'CB' RETURNING *",
            op="delete",
            pre_read={"code": "CB"},
            all_tenants=True,
        ),
        lambda: raw_write(
            raw,
            ITEM,
            "INSERT INTO t356.item (tenant_id, code, qty) SELECT tenant_id, 'CE', 5"
            " FROM t356.item WHERE code = 'CA' RETURNING *",
            op="insert",
            all_tenants=True,
        ),
        lambda: raw_write(
            raw,
            ITEM,
            "INSERT INTO t356.item (tenant_id, code, qty) SELECT tenant_id, 'CA', 6"
            " FROM t356.item WHERE code = 'CA'"
            " ON CONFLICT (tenant_id, code) DO UPDATE SET qty = EXCLUDED.qty RETURNING *",
            op="upsert",
            pre_read={"code": "CA"},
            all_tenants=True,
        ),
    ]
    raw.savepoints = 0
    try:
        for write in writes:
            with pytest.raises(RuntimeError, match="refused"):
                await write()
            assert await _items(conn) == before  # the transaction goes on, unchanged
    finally:
        registration.remove()
    assert raw.savepoints == len(writes)


async def test_a_write_without_hooks_takes_no_savepoint(
    conn: TenantConnection, raw: _Counting
) -> None:
    await insert(conn, ITEM, {"code": "NS"})
    await update_where(conn, ITEM, {"qty": 1}, {"code": "NS"})
    await upsert(conn, ITEM, {"code": "NS", "qty": 2}, conflict=["code"], update=["qty"])
    await delete_where(conn, ITEM, {"code": "NS"})
    assert raw.savepoints == 0
    assert len(raw.statements) == 4  # one statement per write, nothing else


# ---------------------------------------------------------------------------
# A raw write's pre-read runs inside the savepoint, like a typed write's
# ---------------------------------------------------------------------------
_RAW_STATEMENTS: dict[WriteOp, str] = {
    "update": "UPDATE t356.item SET qty = 2 WHERE tenant_id = $1 AND code = 'LK' RETURNING *",
    "delete": "DELETE FROM t356.item WHERE tenant_id = $1 AND code = 'LK' RETURNING *",
    "upsert": (
        "INSERT INTO t356.item (tenant_id, code, qty) VALUES ($1, 'LK', 3)"
        " ON CONFLICT (tenant_id, code) DO UPDATE SET qty = EXCLUDED.qty RETURNING *"
    ),
}


#: The same statements for every tenant: no ``$1``, the rows named by ``code``.
_RAW_ALL_TENANTS: dict[WriteOp, str] = {
    "update": "UPDATE t356.item SET qty = 2 WHERE code = 'LK' RETURNING *",
    "delete": "DELETE FROM t356.item WHERE code = 'LK' RETURNING *",
    "upsert": (
        "INSERT INTO t356.item (tenant_id, code, qty) SELECT tenant_id, 'LK', 3"
        " FROM t356.item WHERE code = 'LK'"
        " ON CONFLICT (tenant_id, code) DO UPDATE SET qty = EXCLUDED.qty RETURNING *"
    ),
}


@pytest.mark.parametrize("all_tenants", [False, True])
@pytest.mark.parametrize("op", ["update", "delete", "upsert"])
async def test_a_raw_pre_read_runs_inside_the_savepoint(
    conn: TenantConnection, raw: _Counting, op: WriteOp, all_tenants: bool
) -> None:
    await insert(conn, ITEM, {"code": "LK", "qty": 1})
    hooks = _Recorder(ITEM)
    raw.order.clear()
    try:
        if all_tenants:
            await raw_write(
                raw,
                ITEM,
                _RAW_ALL_TENANTS[op],
                op=op,
                pre_read={"code": "LK"},
                all_tenants=True,
            )
        else:
            await raw_write(
                conn, ITEM, _RAW_STATEMENTS[op], conn.tenant_id, op=op, pre_read={"code": "LK"}
            )
    finally:
        hooks.remove()
    locking = [
        i for i, text in enumerate(raw.order) if text.endswith(("FOR UPDATE", "FOR NO KEY UPDATE"))
    ]
    assert len(locking) == 1
    assert raw.order.index(_SAVEPOINT) < locking[0]
    assert [change.old["qty"] for change in hooks.of("after")[0].changes if change.old] == [1]


async def test_a_delete_pre_read_locks_for_update(
    conn: TenantConnection, raw: _Counting, recorder: _Recorder
) -> None:
    """A delete takes the strongest row lock, as the DELETE itself does."""
    row = await insert(conn, ITEM, {"code": "DL"})
    raw.statements.clear()
    await delete(conn, ITEM, row["id"])
    assert raw.statements[0].endswith(" FOR UPDATE")


async def test_a_hooked_update_does_not_block_a_foreign_key_insert(
    committed_tenant: UUID,
) -> None:
    """The update pre-read is FOR NO KEY UPDATE: an insert referencing the row proceeds."""
    writer = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    other = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    scoped = TenantConnection(writer, committed_tenant)
    recorder = _Recorder(ITEM)
    try:
        row = await insert(scoped, ITEM, {"code": "FK", "qty": 1})  # autocommit: committed
        async with writer.transaction():
            await update(scoped, ITEM, row["id"], {"qty": 2})
            # The row stays locked until the writer commits; the child insert
            # only needs KEY SHARE on it.
            await other.execute("SET lock_timeout = '1s'")
            await other.execute(
                "INSERT INTO t356.item_line (tenant_id, parent_id, note) VALUES ($1, $2, 'fk')",
                committed_tenant,
                row["id"],
            )
    finally:
        recorder.remove()
        await other.execute("DELETE FROM t356.item_line WHERE tenant_id = $1", committed_tenant)
        await writer.close()
        await other.close()


@pytest.mark.parametrize("all_tenants", [False, True])
@pytest.mark.parametrize("op", ["update", "delete"])
async def test_a_raw_pre_read_stays_locked_until_the_statement_on_an_autocommit_connection(
    committed_tenant: UUID, op: WriteOp, all_tenants: bool
) -> None:
    """No outer transaction: the pre-read's ``FOR UPDATE`` must outlive the before hooks."""
    writer = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    other = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    scoped = TenantConnection(writer, committed_tenant)
    locked: list[bool] = []
    try:
        row = await insert(scoped, ITEM, {"code": "LK", "qty": 1})  # autocommit: committed

        async def probe(event: WriteEvent) -> None:
            try:
                await other.fetch(
                    "SELECT 1 FROM t356.item WHERE id = $1 FOR UPDATE NOWAIT", row["id"]
                )
            except asyncpg.LockNotAvailableError:
                locked.append(True)
            else:
                locked.append(False)

        registration = write_hooks.register(ITEM, probe, when="before")
        try:
            if all_tenants:
                await raw_write(
                    writer,
                    ITEM,
                    _RAW_ALL_TENANTS[op],
                    op=op,
                    pre_read={"code": "LK"},
                    all_tenants=True,
                )
            else:
                await raw_write(
                    scoped,
                    ITEM,
                    _RAW_STATEMENTS[op],
                    committed_tenant,
                    op=op,
                    pre_read={"code": "LK"},
                )
        finally:
            registration.remove()
    finally:
        await writer.close()
        await other.close()
    assert locked == [True]


class _FailingCommit:
    """A transaction whose commit fails, like a deferred constraint at COMMIT."""

    async def start(self) -> None:
        return None

    async def commit(self) -> None:
        raise RuntimeError("deferred constraint violated")

    async def rollback(self) -> None:
        return None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.commit()


class _FailingCommitConnection:
    def transaction(self, **kwargs: Any) -> _FailingCommit:
        return _FailingCommit()


async def test_a_failed_commit_forgets_the_enablement_memo() -> None:
    scoped = TenantConnection(_FailingCommitConnection(), uuid.uuid4())
    memo = frozenset({"t356mod"})

    scoped.enabled_modules_memo = memo
    explicit = scoped.transaction()
    await explicit.start()
    with pytest.raises(RuntimeError, match="deferred"):
        await explicit.commit()
    assert scoped.enabled_modules_memo is None

    scoped.enabled_modules_memo = memo
    with pytest.raises(RuntimeError, match="deferred"):
        async with scoped.transaction():
            pass  # the commit at the end of the block fails
    assert scoped.enabled_modules_memo is None
