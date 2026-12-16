"""The in-memory double behaves like Postgres (issue #356, round 2).

Every scenario runs twice with the same write calls: on a
:class:`TenantConnection` to Postgres and on :class:`InMemoryTables`. Each
side runs inside a savepoint (``connection.transaction()``), so a scenario
that raises leaves nothing behind on either side; the test then compares
what the scenario returned (or the type of what it raised) and the rows
left in the table, without generated ids.
"""

from __future__ import annotations

import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core import sdk
from erp_core.data import TenantConnection
from erp_core.testing import InMemoryTables, memory_engine

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL",
    "postgresql://erp_engine:postgres@127.0.0.1:55433/justerp",
)

pytestmark = pytest.mark.db

T = sdk.Table(
    "t356p.item",
    columns=("code", "qty", "status", "note"),
    unique=(("tenant_id", "code"),),
    defaults={"status": "draft"},
)

_SCHEMA = (
    "CREATE SCHEMA IF NOT EXISTS t356p",
    """CREATE TABLE IF NOT EXISTS t356p.item (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      tenant_id uuid NOT NULL,
      code text NOT NULL,
      qty numeric,
      status text NOT NULL DEFAULT 'draft',
      note text,
      UNIQUE (tenant_id, code)
    )""",
    "GRANT USAGE ON SCHEMA t356p TO erp_engine",
    "GRANT ALL ON ALL TABLES IN SCHEMA t356p TO erp_engine",
)

type Scenario = Callable[[Any], Awaitable[Any]]


@pytest_asyncio.fixture(scope="module")
async def schema() -> AsyncIterator[None]:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for statement in _SCHEMA:
            await admin.execute(statement)
        yield
    finally:
        await admin.execute("DROP SCHEMA IF EXISTS t356p CASCADE")
        await admin.close()


def _strip(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key not in ("id", "tenant_id")}


def _rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted((_strip(row) for row in rows), key=lambda row: str(row["code"]))


def _codes(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(str(row["code"]) for row in rows)


async def _run(connection: Any, scenario: Scenario) -> tuple[str, Any]:
    try:
        async with connection.transaction():
            return ("ok", await scenario(connection))
    except Exception as exc:  # noqa: BLE001 the error type is the result
        return ("error", type(exc).__name__)


async def _both(scenario: Scenario) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    tenant = uuid.uuid4()
    connection = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    transaction = connection.transaction()
    await transaction.start()
    try:
        postgres = TenantConnection(connection, tenant)
        on_postgres = await _run(postgres, scenario)
        stored = await postgres.fetch("SELECT * FROM t356p.item WHERE tenant_id = $1", tenant)
        sql_side = (on_postgres, _rows([dict(row) for row in stored]))
    finally:
        await transaction.rollback()
        await connection.close()
    tables = InMemoryTables()
    memory = memory_engine(tenant_id=tenant, tables=tables).tx.connection
    memory_side = (await _run(memory, scenario), _rows(tables.rows(T, tenant_id=tenant)))
    return sql_side, memory_side


class _Recorder:
    """Records (op, when, old codes, new codes) of every hook call on ``T``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str], list[str]]] = []
        self._registrations = [
            sdk.write_hooks.register(T, self._hook, when=when) for when in ("before", "after")
        ]

    async def _hook(self, event: sdk.WriteEvent) -> None:
        old = sorted(str(c.old["code"]) for c in event.changes if c.old)
        new = sorted(str(c.new["code"]) for c in event.changes if c.new and "code" in c.new)
        self.calls.append((event.op, event.when, old, new))

    def remove(self) -> None:
        for registration in self._registrations:
            registration.remove()


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
async def s_notin_null(conn: Any) -> Any:
    await sdk.insert_many(conn, T, [{"code": "a", "status": "x"}, {"code": "b", "note": None}])
    await sdk.update_where(conn, T, {"qty": 1}, {"code": "a"})
    return _codes(await sdk.update_where(conn, T, {"status": "z"}, {"note": sdk.NotIn(["q"])}))


async def s_notin_list_with_null(conn: Any) -> Any:
    await sdk.insert_many(conn, T, [{"code": "a", "note": "x"}, {"code": "b", "note": "q"}])
    return _codes(await sdk.update_where(conn, T, {"qty": 1}, {"note": sdk.NotIn(["q", None])}))


async def s_in_with_null(conn: Any) -> Any:
    await sdk.insert_many(conn, T, [{"code": "a", "note": "x"}, {"code": "b"}])
    return _codes(await sdk.update_where(conn, T, {"qty": 1}, {"note": sdk.In(["x", None])}))


async def s_inc_null(conn: Any) -> Any:
    row = await sdk.insert(conn, T, {"code": "a"})
    return _strip(await sdk.update(conn, T, row["id"], {"qty": sdk.Increment(2)}) or {})


async def s_default(conn: Any) -> Any:
    return _strip(await sdk.insert(conn, T, {"code": "a"}))


async def s_dup(conn: Any) -> Any:
    await sdk.insert(conn, T, {"code": "a"})
    await sdk.insert(conn, T, {"code": "a"})


async def s_dup_batch_upsert(conn: Any) -> Any:
    return _rows(
        await sdk.upsert_many(
            conn,
            T,
            [{"code": "a", "qty": 1}, {"code": "a", "qty": 2}],
            conflict=["code"],
            update=["qty"],
        )
    )


async def s_dup_batch_upsert_existing(conn: Any) -> Any:
    await sdk.insert(conn, T, {"code": "a"})
    return _rows(
        await sdk.upsert_many(
            conn,
            T,
            [{"code": "a", "qty": 1}, {"code": "a", "qty": 2}],
            conflict=["code"],
            update=["qty"],
        )
    )


async def s_dup_batch_do_nothing(conn: Any) -> Any:
    rows = await sdk.upsert_many(
        conn, T, [{"code": "a", "qty": 1}, {"code": "a", "qty": 2}], conflict=["code"]
    )
    return _rows(rows)


async def s_lt_null(conn: Any) -> Any:
    await sdk.insert_many(conn, T, [{"code": "a"}, {"code": "b", "qty": 1}])
    return _codes(await sdk.update_where(conn, T, {"note": "n"}, {"qty": sdk.Lt(5)}))


async def s_ne_null(conn: Any) -> Any:
    await sdk.insert_many(
        conn, T, [{"code": "a"}, {"code": "b", "note": "x"}, {"code": "c", "note": "y"}]
    )
    return _codes(await sdk.update_where(conn, T, {"qty": 1}, {"note": sdk.Ne("x")}))


async def s_append_null(conn: Any) -> Any:
    row = await sdk.insert(conn, T, {"code": "a"})
    return _strip(await sdk.update(conn, T, row["id"], {"note": sdk.Append("x")}) or {})


async def s_coalesce(conn: Any) -> Any:
    await sdk.insert_many(conn, T, [{"code": "a"}, {"code": "b", "qty": 7}])
    return _rows(await sdk.update_where(conn, T, {"qty": sdk.Coalesce(5)}, {}))


async def s_column_compare(conn: Any) -> Any:
    await sdk.insert_many(
        conn, T, [{"code": "a", "note": "a"}, {"code": "b", "note": "x"}, {"code": "c"}]
    )
    return _codes(await sdk.update_where(conn, T, {"qty": 1}, {"note": sdk.Ne(sdk.Column("code"))}))


async def s_like(conn: Any) -> Any:
    await sdk.insert_many(conn, T, [{"code": "theme/a"}, {"code": "themes"}, {"code": "x"}])
    return _codes(await sdk.delete_where(conn, T, {"code": sdk.Like("theme/%")}))


async def s_in_rows(conn: Any) -> Any:
    await sdk.insert_many(
        conn, T, [{"code": "a", "note": "x"}, {"code": "b"}, {"code": "c", "note": "y"}]
    )
    pairs = sdk.InRows([("a", "x"), ("b", None), ("c", "x")])
    return _codes(await sdk.update_where(conn, T, {"qty": 1}, {("code", "note"): pairs}))


async def s_untargeted_do_nothing(conn: Any) -> Any:
    await sdk.insert(conn, T, {"code": "a"})
    rows = await sdk.upsert_many(
        conn, T, [{"code": "a"}, {"code": "b"}, {"code": "b"}], conflict=None
    )
    return _rows(rows)


async def s_failed_batch_in_a_savepoint(conn: Any) -> Any:
    await sdk.insert(conn, T, {"code": "a"})
    try:
        async with conn.transaction():
            await sdk.insert_many(conn, T, [{"code": "b"}, {"code": "a"}])
    except asyncpg.UniqueViolationError:
        pass
    return "caught"


async def s_unique_violation_by_update(conn: Any) -> Any:
    await sdk.insert_many(conn, T, [{"code": "a"}, {"code": "b"}])
    await sdk.update_where(conn, T, {"code": "a"}, {"code": "b"})


async def s_hook_batches(conn: Any) -> Any:
    recorder = _Recorder()
    try:
        await sdk.insert_many(conn, T, [{"code": "a"}, {"code": "b"}, {"code": "c"}])
        await sdk.update_where(conn, T, {"qty": 1}, {"code": sdk.In(["a", "b"])})
        await sdk.update_where(conn, T, {"qty": 2}, {"code": "nope"})
        await sdk.upsert_many(
            conn,
            T,
            [{"code": "c", "qty": 3}, {"code": "d", "qty": 4}],
            conflict=["code"],
            update=["qty"],
        )
        await sdk.delete_where(conn, T, {"qty": sdk.Lt(4)})
    finally:
        recorder.remove()
    return recorder.calls


async def s_raising_after_hook(conn: Any) -> Any:
    async def refuse(event: sdk.WriteEvent) -> None:
        raise RuntimeError("refused")

    await sdk.insert(conn, T, {"code": "a", "qty": 1})
    registration = sdk.write_hooks.register(T, refuse, when="after")
    try:
        # Caught: the write's own savepoint already undid it.
        with contextlib.suppress(RuntimeError):
            await sdk.update_where(conn, T, {"qty": 2}, {})
    finally:
        registration.remove()
    return "caught"


async def s_hook_assignments(conn: Any) -> Any:
    async def stamp(event: sdk.WriteEvent) -> None:
        if event.op in ("update", "upsert"):
            event.assignments["note"] = sdk.Append("!")

    await sdk.insert_many(conn, T, [{"code": "a"}, {"code": "b", "note": "x"}])
    registration = sdk.write_hooks.register(T, stamp, when="before")
    try:
        await sdk.update_where(conn, T, {"qty": 1}, {})
        await sdk.upsert(conn, T, {"code": "a", "qty": 2}, conflict=["code"], update=["qty"])
    finally:
        registration.remove()
    return "done"


SCENARIOS: list[Scenario] = [
    s_notin_null,
    s_notin_list_with_null,
    s_in_with_null,
    s_inc_null,
    s_default,
    s_dup,
    s_dup_batch_upsert,
    s_dup_batch_upsert_existing,
    s_dup_batch_do_nothing,
    s_lt_null,
    s_ne_null,
    s_append_null,
    s_coalesce,
    s_column_compare,
    s_like,
    s_in_rows,
    s_untargeted_do_nothing,
    s_failed_batch_in_a_savepoint,
    s_unique_violation_by_update,
    s_hook_batches,
    s_raising_after_hook,
    s_hook_assignments,
]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda scenario: scenario.__name__)
async def test_the_double_matches_postgres(schema: None, scenario: Scenario) -> None:
    on_postgres, in_memory = await _both(scenario)
    assert in_memory == on_postgres
