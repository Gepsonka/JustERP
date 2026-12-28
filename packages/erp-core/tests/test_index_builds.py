"""How large tables get their indexes without stopping anybody's save (issue #499).

The metadata sync registers them, and the worker builds them at night, one at a
time in the whole installation. Each test works on its own scratch table, which
has two waiting indexes unless it says otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, Self
from uuid import uuid4

import asyncpg
import pytest
from erp_core.metadata import index_builds, indexes
from erp_core.metadata.index_builds import build_waiting_indexes
from erp_core.metadata.indexes import (
    IndexManagementError,
    build_night,
    columns_in_list_order,
    ensure_field_index,
    ensure_list_index,
    release_unwanted_list_indexes,
)
from erp_core.testing.database_proxy import database_proxy
from erp_core.testing.locks import RowQueue
from erp_core.testing.schema import create_entity_table

TABLE = "bigidx"
OWNER = f"tst.ix_{TABLE}_owner_id_list"
STATUS = f"tst.ix_{TABLE}_status_list"
BOTH = {OWNER, STATUS}

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


def test_the_night_is_the_next_one_and_not_the_one_that_has_begun() -> None:
    evening = datetime(2026, 12, 27, 22, 0, tzinfo=UTC)
    after_midnight = datetime(2026, 12, 28, 1, 0, tzinfo=UTC)
    start = datetime(2026, 12, 28, 2, 15, tzinfo=UTC)
    assert build_night(evening) == build_night(after_midnight) == start
    assert build_night(start) == start + timedelta(days=1)
    assert build_night(evening, 4) == start + timedelta(days=3)


#: So that a test that goes wrong fails: a statement that waits for ever, or a
#: transaction left open, would keep the table from every later test.
LIMITS = {
    "application_name": "test_index_builds",
    "lock_timeout": "15s",
    "statement_timeout": "30s",
    "idle_in_transaction_session_timeout": "60s",
}


@asynccontextmanager
async def _connection() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(DSN, server_settings=LIMITS)
    try:
        yield connection
    finally:
        connection.terminate()


@asynccontextmanager
async def _started(run: Coroutine[Any, Any, list[str]]) -> AsyncIterator[asyncio.Task[list[str]]]:
    """A run beside the test, which never outlives the block."""
    task = asyncio.create_task(run)
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.wait([task], timeout=15)


async def _forget(connection: asyncpg.Connection) -> None:
    """Remove the scratch table, also from under what a failed test left running."""
    await connection.execute(
        "select pg_terminate_backend(pid, 10000) from pg_stat_activity"
        " where datname = current_database() and application_name = $1"
        " and pid <> pg_backend_pid()",
        LIMITS["application_name"],
    )
    await connection.execute(f"drop table if exists tst.{TABLE}")
    await connection.execute(
        "delete from core.managed_index where schema_name = 'tst' and table_name = $1", TABLE
    )


@pytest.fixture
async def table() -> AsyncIterator[asyncpg.Connection]:
    async with _connection() as connection:
        await connection.execute("create schema if not exists tst")
        await _forget(connection)
        await create_entity_table(connection, "tst", TABLE)
        await connection.execute(f"alter table tst.{TABLE} add column status text")
        try:
            yield connection
        finally:
            await _forget(connection)


@pytest.fixture
async def conn(table: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch) -> asyncpg.Connection:
    """A connection beside the scratch table, whose two list indexes wait for their build."""
    with monkeypatch.context() as patched:
        patched.setattr(indexes, "_BUILD_AT_ONCE_BYTES", -1)
        async with table.transaction():  # like the sync
            for column in ("owner_id", "status"):
                await ensure_list_index(table, "tst", TABLE, column)
    return table


async def _state(conn: asyncpg.Connection) -> dict[str, bool]:
    """The two list indexes that exist, and whether Postgres uses them."""
    rows = await conn.fetch(
        "select 'tst.' || c.relname as name, i.indisvalid from pg_index i"
        " join pg_class c on c.oid = i.indexrelid"
        " where i.indrelid = $1::regclass and c.relname like '%\\_list'",
        f"tst.{TABLE}",
    )
    return {row["name"]: row["indisvalid"] for row in rows}


async def _registry(conn: asyncpg.Connection, name: str) -> asyncpg.Record:
    row = await conn.fetchrow("select * from core.managed_index where index_name = $1", name)
    assert row is not None
    return row


async def _set(conn: asyncpg.Connection, assignment: str, name: str | None = None) -> None:
    """Change the registry rows of the table, or only the one called ``name``."""
    await conn.execute(
        f"update core.managed_index set {assignment}"  # noqa: S608 fixed text
        " where table_name = $1 and index_name = coalesce($2, index_name)",
        TABLE,
        name,
    )


async def _save(connection: asyncpg.Connection) -> None:
    await connection.execute(
        f"insert into tst.{TABLE} (tenant_id, name) values ($1, $2)",  # noqa: S608 fixed name
        uuid4(),
        uuid4().hex,
    )


@asynccontextmanager
async def _open_save() -> AsyncIterator[asyncpg.Connection]:
    """Somebody's transaction that has written to the table and is not finished."""
    async with _connection() as somebody:
        await somebody.execute("begin")
        await _save(somebody)
        yield somebody  # closing the connection ends the transaction


async def _until_a_build_waits(conn: asyncpg.Connection) -> int:
    """Until a build waits for somebody's transaction; the process id of its backend."""
    async with asyncio.timeout(20):
        while True:
            pid = await conn.fetchval(
                "select pid from pg_stat_progress_create_index"
                " where relid = $1::regclass and phase like 'waiting%'",
                f"tst.{TABLE}",
            )
            if pid is not None:
                return int(pid)
            await asyncio.sleep(0.02)


@pytest.mark.db
async def test_a_table_over_16_megabytes_is_left_to_the_worker(table: asyncpg.Connection) -> None:
    fill = (
        f"insert into tst.{TABLE} (tenant_id, name, status)"  # noqa: S608 fixed name
        " select $1, n::text, repeat('x', 7500) from generate_series($2::int, $3::int) n"
    )
    await table.execute(f"alter table tst.{TABLE} alter column status set storage plain")
    tenant_id = uuid4()
    await table.execute(fill, tenant_id, 1, 1900)
    assert await ensure_list_index(table, "tst", TABLE, "owner_id")
    assert await _state(table) == {OWNER: True}
    await table.execute(fill, tenant_id, 1901, 2100)
    await ensure_field_index(table, "tst", TABLE, "created_at")
    row = await _registry(table, f"tst.ix_{TABLE}_tenant_id_created_at")
    assert row["build_after"] == build_night(datetime.now(UTC))


@pytest.mark.db
async def test_each_index_is_built_in_its_night_and_only_then(conn: asyncpg.Connection) -> None:
    assert await build_waiting_indexes(conn) == []
    assert await _state(conn) == {}
    await _set(conn, "build_after = now()")
    assert set(await build_waiting_indexes(conn)) == BOTH
    assert await _state(conn) == dict.fromkeys(BOTH, True)
    definition = await conn.fetchval("select pg_get_indexdef($1::regclass)", STATUS)
    assert definition.endswith("btree (tenant_id, status, modified_at DESC, id)")
    row = await _registry(conn, STATUS)
    assert (row["build_after"], row["build_attempts"], row["build_claimed_until"]) == (
        None,
        0,
        None,
    )
    assert await build_waiting_indexes(conn, at_once=True) == []


@pytest.mark.db
async def test_an_index_in_the_order_of_id_is_built_too(
    table: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(indexes, "_BUILD_AT_ONCE_BYTES", -1)
    name = await ensure_field_index(table, "tst", TABLE, "status")
    assert await build_waiting_indexes(table, at_once=True) == [f"tst.{name}"]
    definition = await table.fetchval("select pg_get_indexdef($1::regclass)", f"tst.{name}")
    assert definition.endswith("btree (tenant_id, status, id)")


@pytest.mark.db
async def test_two_runs_with_two_indexes_on_one_table(conn: asyncpg.Connection) -> None:
    """Two builds at once would wait for each other, and Postgres would end one (deadlock)."""
    async with (
        _connection() as first,
        _connection() as second,
        _open_save() as save,
        _started(build_waiting_indexes(first, at_once=True)) as build,
    ):
        await _until_a_build_waits(conn)
        assert await build_waiting_indexes(second, at_once=True) == []
        await _save(conn)  # nobody's save waits
        # An upgrade that comes meanwhile leaves the unfinished index alone.
        assert await ensure_list_index(conn, "tst", TABLE, "owner_id")
        # Not even without a claim, which could have run out.
        await _set(conn, "build_claimed_until = null")
        assert await build_waiting_indexes(second, at_once=True) == []
        assert not build.done()
        await save.execute("commit")
        assert set(await build) == BOTH
    assert await _state(conn) == dict.fromkeys(BOTH, True)


@pytest.mark.db
async def test_runs_that_start_together_build_each_index_once(conn: asyncpg.Connection) -> None:
    async with (
        _connection() as holder,
        _connection() as first,
        _connection() as second,
    ):
        await holder.execute("begin; lock table core.managed_index in share update exclusive mode")
        async with (
            _started(build_waiting_indexes(first, at_once=True)) as one,
            _started(build_waiting_indexes(second, at_once=True)) as other,
        ):
            # Both are about to claim an index: only one of them can at a time.
            await RowQueue(holder.get_server_pid(), conn).waiting(2)
            await holder.execute("rollback")
            assert sorted(await one + await other) == sorted(BOTH)
    assert await _state(conn) == dict.fromkeys(BOTH, True)


@pytest.mark.db
async def test_a_build_that_does_not_get_ready_is_reported_and_waits_longer_each_time(
    conn: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    """A transaction that stays open all the time: the build can't finish."""
    async with _connection() as worker, _open_save():
        for nights in (2, 4, 8, 16, 32, 32):
            await _set(conn, "build_after = now()", OWNER)
            caplog.clear()
            before = build_night(datetime.now(UTC), nights)
            assert await build_waiting_indexes(worker, seconds=0.3) == []
            row = await _registry(conn, OWNER)
            assert row["build_after"] in (before, build_night(datetime.now(UTC), nights))
            assert row["build_claimed_until"] is None
            assert "a transaction was open all the time" in row["build_error"]
            [record] = [entry for entry in caplog.records if entry.levelno == logging.ERROR]
            assert OWNER in record.getMessage()
        assert await _state(conn) == {OWNER: False}
        assert await worker.fetchval("show statement_timeout") == LIMITS["statement_timeout"]
        # Nothing is due, so the night costs nothing.
        assert await build_waiting_indexes(worker) == []

        # An upgrade does not bring the next try forward.
        assert await ensure_list_index(conn, "tst", TABLE, "owner_id")
        assert (await _registry(conn, OWNER))["build_after"] == row["build_after"]
    # The transaction is over: what the builds left goes, and the index is made.
    assert set(await build_waiting_indexes(conn, at_once=True)) == BOTH
    assert await _state(conn) == dict.fromkeys(BOTH, True)
    row = await _registry(conn, OWNER)
    assert (row["build_error"], row["build_attempts"]) == (None, 0)


@pytest.mark.db
async def test_what_a_failed_build_left_goes_in_the_next_night_and_not_with_the_next_try(
    conn: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    """Postgres may keep a broken index up to date with every save, for up to 32 nights."""
    async with _connection() as worker, _open_save():
        await _set(conn, "build_after = now()", OWNER)
        assert await build_waiting_indexes(worker, seconds=0.3) == []
        failed = await _registry(conn, OWNER)
        assert failed["drop_after"] == build_night(datetime.now(UTC))
        assert failed["drop_after"] < failed["build_after"]

        # Not before its night.
        caplog.clear()
        assert await build_waiting_indexes(worker, seconds=0.3) == []
        assert caplog.records == []

        # Its night, but the transaction is still open: again in the next one.
        await _set(conn, "drop_after = now()", OWNER)
        assert await build_waiting_indexes(worker, seconds=0.3) == []
        assert await _state(conn) == {OWNER: False}
        [record] = [entry for entry in caplog.records if entry.levelno == logging.ERROR]
        assert "was not dropped" in record.getMessage()
        assert dict(await _registry(conn, OWNER)) == dict(failed)
    await _set(conn, "drop_after = now()", OWNER)
    assert await build_waiting_indexes(conn) == []
    assert await _state(conn) == {}
    # The build has the night and the reason that it had.
    assert dict(await _registry(conn, OWNER)) == {**failed, "drop_after": None}


@pytest.mark.db
async def test_a_broken_index_that_somebody_repaired_is_not_dropped(
    conn: asyncpg.Connection,
) -> None:
    async with _connection() as worker, _open_save():
        await _set(conn, "build_after = now()", OWNER)
        assert await build_waiting_indexes(worker, seconds=0.3) == []
    assert await _state(conn) == {OWNER: False}
    await conn.execute(f"reindex index concurrently {OWNER}")
    await _set(conn, "drop_after = now()", OWNER)
    assert await build_waiting_indexes(conn) == []
    assert await _state(conn) == {OWNER: True}


@pytest.mark.db
async def test_a_run_that_is_stopped_while_it_drops_gives_that_back(
    conn: asyncpg.Connection,
) -> None:
    async with _connection() as worker, _open_save() as save:
        await _set(conn, "build_after = now()", OWNER)
        await build_waiting_indexes(worker, seconds=0.3)
        failed = await _registry(conn, OWNER)
        await _set(conn, "drop_after = now()", OWNER)
        async with _started(build_waiting_indexes(worker)) as drop:
            await RowQueue(save.get_server_pid(), conn).waiting(1)
            drop.cancel()
            with pytest.raises(asyncio.CancelledError):
                await drop
        row = await _registry(conn, OWNER)
        assert row["drop_after"] <= await conn.fetchval("select clock_timestamp()")
        assert (row["build_attempts"], row["build_after"], row["build_claimed_until"]) == (
            1,
            failed["build_after"],
            None,
        )
    assert await build_waiting_indexes(conn) == []
    assert await _state(conn) == {}


@pytest.mark.db
async def test_an_upgrade_accepts_an_index_that_is_finished_while_it_looks(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    usable = indexes.index_is_usable

    async def finished_first(connection: Any, qualified: str) -> bool | None:
        monkeypatch.setattr(indexes, "index_is_usable", usable)
        async with _connection() as worker:
            await build_waiting_indexes(worker, at_once=True)
        return await usable(connection, qualified)

    monkeypatch.setattr(indexes, "index_is_usable", finished_first)
    assert f"tst.{await ensure_list_index(conn, 'tst', TABLE, 'owner_id')}" == OWNER
    assert await _state(conn) == dict.fromkeys(BOTH, True)


@pytest.mark.db
async def test_nobodys_save_waits_while_a_broken_index_is_dropped(
    conn: asyncpg.Connection,
) -> None:
    async with _connection() as worker, _open_save() as save:
        await build_waiting_indexes(worker, at_once=True, seconds=0.3)
        assert await _state(conn) == dict.fromkeys(BOTH, False)
        async with _started(build_waiting_indexes(worker, at_once=True)) as build:
            await RowQueue(save.get_server_pid(), conn).waiting(1)
            assert await conn.fetchval(
                "select query from pg_stat_activity where pid = $1", worker.get_server_pid()
            ) == (f'DROP INDEX CONCURRENTLY IF EXISTS "tst"."ix_{TABLE}_owner_id_list"')
            await conn.execute("set lock_timeout = '3s'")
            await _save(conn)
            assert not build.done()
            await save.execute("commit")
            assert set(await build) == BOTH


@pytest.mark.db
async def test_after_a_killed_run_the_next_one_waits_for_its_claim_and_then_repairs(
    conn: asyncpg.Connection,
) -> None:
    async with (
        _connection() as killed,
        _open_save(),
        _started(build_waiting_indexes(killed, at_once=True)) as build,
    ):
        pid = await _until_a_build_waits(conn)
        await conn.execute("select pg_terminate_backend($1, 10000)", pid)
        with suppress(asyncpg.PostgresError, asyncpg.InterfaceError):
            await build
    claimed = await _registry(conn, OWNER)
    assert claimed["build_claimed_until"] > datetime.now(UTC) + timedelta(hours=2)
    assert claimed["build_after"] == build_night(datetime.now(UTC), 2)
    assert await _state(conn) == {OWNER: False}
    async with _connection() as worker:
        assert await build_waiting_indexes(worker, at_once=True) == []
        await _set(conn, "build_claimed_until = now()")
        assert set(await build_waiting_indexes(worker, at_once=True)) == BOTH
    assert await _state(conn) == dict.fromkeys(BOTH, True)


@pytest.mark.db
async def test_a_build_whose_connection_dies_without_a_word_ends_with_its_claim(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_builds, "_SETTLE_SECONDS", 1.0)
    async with database_proxy(DSN) as proxy, _open_save():
        worker = await asyncpg.connect(proxy.dsn, server_settings=LIMITS)
        try:
            async with _started(build_waiting_indexes(worker, at_once=True, seconds=2)) as build:
                await _until_a_build_waits(conn)
                proxy.fall_silent()
                done, _ = await asyncio.wait([build], timeout=30)
                worker.terminate()  # also when it did not end by itself
                assert done
                with pytest.raises((asyncpg.PostgresConnectionError, asyncpg.InterfaceError)):
                    await build
        finally:
            worker.terminate()


@pytest.mark.db
async def test_an_index_postgres_finished_without_the_worker_is_kept(
    conn: asyncpg.Connection,
) -> None:
    await conn.execute(
        f"create index ix_{TABLE}_status_list on tst.{TABLE}"
        " (tenant_id, status, modified_at desc, id)"
    )
    made = await conn.fetchval("select $1::regclass::oid", STATUS)
    assert set(await build_waiting_indexes(conn, at_once=True)) == BOTH
    assert await conn.fetchval("select $1::regclass::oid", STATUS) == made


@pytest.mark.db
async def test_somebodys_index_under_the_name_is_reported_and_kept(
    conn: asyncpg.Connection,
) -> None:
    await conn.execute(f"create index ix_{TABLE}_status_list on tst.{TABLE} (tenant_id, status)")
    assert await build_waiting_indexes(conn, at_once=True) == [OWNER]
    assert "is not on the columns" in (await _registry(conn, STATUS))["build_error"]
    assert (await _state(conn))[STATUS] is True


@pytest.mark.db
async def test_a_run_that_is_stopped_gives_the_index_back(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker restarts: that is not a failed build."""

    class Ahead(datetime):
        """The clock of a worker that is ahead of the database."""

        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return super().now(tz) + timedelta(hours=1)

    monkeypatch.setattr(index_builds, "datetime", Ahead)
    async with (
        _connection() as worker,
        _open_save(),
        _started(build_waiting_indexes(worker, at_once=True)) as build,
    ):
        await _until_a_build_waits(conn)
        build.cancel()
        with pytest.raises(asyncio.CancelledError):
            await build
        row = await _registry(conn, OWNER)
        assert row["build_after"] <= await conn.fetchval("select clock_timestamp()")
        assert (row["build_attempts"], row["build_claimed_until"]) == (0, None)
    async with _connection() as next_worker:
        assert await build_waiting_indexes(next_worker) == [OWNER]


@pytest.mark.db
async def test_an_index_nobody_wants_any_more_does_not_stay(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upgrade that drops the field is faster than the build."""
    build = index_builds._build

    async def released_first(connection: Any, index: Any) -> None:
        async with _connection() as upgrade:
            await release_unwanted_list_indexes(upgrade, "tst", TABLE, ())
        await build(connection, index)

    monkeypatch.setattr(index_builds, "_build", released_first)
    assert await build_waiting_indexes(conn, at_once=True) == []
    assert await _state(conn) == {}


@pytest.mark.db
async def test_a_dropped_index_is_wanted_again_after_the_next_upgrade(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    await build_waiting_indexes(conn, at_once=True)
    await conn.execute(f"drop index {STATUS}")
    monkeypatch.setattr(indexes, "_BUILD_AT_ONCE_BYTES", -1)
    await ensure_list_index(conn, "tst", TABLE, "status")
    assert await build_waiting_indexes(conn, at_once=True) == [STATUS]


@pytest.mark.db
async def test_a_build_needs_a_connection_without_a_transaction(conn: asyncpg.Connection) -> None:
    async with conn.transaction():
        with pytest.raises(IndexManagementError, match="without a transaction"):
            await build_waiting_indexes(conn)


@pytest.mark.db
async def test_only_a_finished_index_in_the_order_of_lists_counts_as_one(
    table: asyncpg.Connection,
) -> None:
    for column in ("parked", "oldest", "partial", "alone", "other_order"):
        await table.execute(f"alter table tst.{TABLE} add column {column} text")
    on = f"on tst.{TABLE} (tenant_id"
    for definition in (
        f"index {on}, status, modified_at desc, id)",
        f"index {on}, parked, modified_at desc, id)",
        f"index {on}, oldest, modified_at, id)",
        f"index {on}, partial, modified_at desc, id) where deleted_at is null",
        f"index {on}, alone)",
        f"index {on}, modified_at desc, id, other_order)",
    ):
        await table.execute(f"create {definition}")
    await table.execute(
        "update pg_index set indisvalid = false"  # noqa: S608 fixed name
        f" where indexrelid = 'tst.{TABLE}_tenant_id_parked_modified_at_id_idx'::regclass"
    )
    assert await columns_in_list_order(table, "tst", TABLE) == {"status"}
    assert await columns_in_list_order(table, "tst", "no_such_table") == frozenset()
