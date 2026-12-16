"""The single write path and its write hooks (issue #356).

Scratch tables in schema ``t356`` stand in for a kernel or module table and
its child table. Every test runs in one engine transaction on a
:class:`TenantConnection` (the runtime tenant guard is enforced in tests) and
rolls it back, so nothing persists.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import (
    NOW,
    AddExcluded,
    Append,
    Cast,
    Column,
    In,
    Increment,
    JsonbMerge,
    Like,
    Lt,
    Ne,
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
from erp_core.data import writes as writes_module

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL",
    "postgresql://erp_engine:postgres@127.0.0.1:55433/justerp",
)

pytestmark = pytest.mark.db

ITEM = Table("t356.item", columns=("code", "qty", "status", "tags", "touched_at"))
LINE = Table("t356.item_line", columns=("parent_id", "idx", "note"))
ASSET = Table(
    "t356.asset", columns=("kind", "company_id", "path", "total", "done", "log", "expires_at")
)
SETTING = Table("t356.setting", columns=("value",), key=("key",), tenant_column=None)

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
      UNIQUE (tenant_id, code)
    )""",
    """CREATE TABLE IF NOT EXISTS t356.item_line (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      tenant_id uuid NOT NULL,
      parent_id uuid NOT NULL REFERENCES t356.item (id) ON DELETE CASCADE,
      idx integer NOT NULL DEFAULT 0,
      note text
    )""",
    "CREATE TABLE IF NOT EXISTS t356.setting (key text PRIMARY KEY, value text)",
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


class _Counting:
    """A connection proxy that counts the statements sent to Postgres."""

    def __init__(self, connection: asyncpg.Connection) -> None:
        self._connection = connection
        self.statements: list[str] = []

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        self.statements.append(query)
        rows: list[Any] = await self._connection.fetch(query, *args)
        return rows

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
    monkeypatch.setattr(writes_module, "MAX_PARAMS", 30)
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
    assert raw.statements[0].endswith("FOR UPDATE")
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
