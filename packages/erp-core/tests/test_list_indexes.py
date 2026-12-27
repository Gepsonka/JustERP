"""Indexes for the lists of one status or one owner, and how large tables get theirs (issue #499).

The metadata sync wants them; on a large table the worker builds them, so that
nobody's save waits. Each test works on its own scratch table.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from erp_core.metadata import indexes
from erp_core.metadata.indexes import (
    IndexManagementError,
    build_waiting_indexes,
    ensure_field_index,
    ensure_list_index,
    list_index_name,
    listed_by,
    release_unwanted_list_indexes,
)
from erp_core.testing.schema import create_entity_table

TABLE = "listidx"
STATUS = f"ix_{TABLE}_status_list"
OWNER = f"ix_{TABLE}_owner_id_list"

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


def _wanted(**changes: Any) -> set[str]:
    entity: dict[str, Any] = {
        "is_child": False,
        "is_singleton": False,
        "filter_selects": ["kind", "status"],
        "has_own_documents": True,
    }
    return set(listed_by(**{**entity, **changes}))


def test_which_lists_get_an_index() -> None:
    assert _wanted() == {"status", "owner_id"}
    assert _wanted(has_own_documents=False) == {"status"}
    assert _wanted(filter_selects=["kind"]) == {"owner_id"}
    # The rows of a child type follow their document, and a singleton is one row.
    assert _wanted(is_child=True) == set()
    assert _wanted(is_singleton=True) == set()


def test_a_long_name_fits() -> None:
    names = {list_index_name("t" * 60, column) for column in ("status", "owner_id")}
    assert len(names) == 2
    assert all(len(name) <= 63 for name in names)


@pytest.fixture
async def conn() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(DSN)
    await connection.execute("create schema if not exists tst")
    await _forget(connection)
    await create_entity_table(connection, "tst", TABLE)
    await connection.execute(f"alter table tst.{TABLE} add column status text")
    try:
        yield connection
    finally:
        await _forget(connection)
        await connection.close()


async def _forget(connection: asyncpg.Connection) -> None:
    await connection.execute(f"drop table if exists tst.{TABLE}")
    await connection.execute(
        "delete from core.managed_index where schema_name = 'tst' and table_name = $1", TABLE
    )


async def _indexes(conn: asyncpg.Connection) -> dict[str, tuple[str, bool]]:
    """The engine's column indexes of the scratch table: their keys, and whether they are usable."""
    rows = await conn.fetch(
        "select c.relname, pg_get_indexdef(c.oid) as definition, i.indisvalid"
        " from pg_index i join pg_class c on c.oid = i.indexrelid"
        " where i.indrelid = $1::regclass and (c.relname like '%\\_list' or c.relname like"
        " '%\\_id\\_status')",
        f"tst.{TABLE}",
    )
    return {
        row["relname"]: (row["definition"].partition("btree ")[2], row["indisvalid"])
        for row in rows
    }


async def _registered(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch(
        "select short_name from core.managed_index where schema_name = 'tst' and table_name = $1",
        TABLE,
    )
    return {row["short_name"] for row in rows}


@pytest.mark.db
async def test_the_index_has_the_order_of_the_list(conn: asyncpg.Connection) -> None:
    for _ in range(2):
        assert await ensure_list_index(conn, "tst", TABLE, "status") == STATUS
        assert await ensure_list_index(conn, "tst", TABLE, "owner_id") == OWNER
    # A list sorted by status is in the order of id, so its index stays.
    await ensure_field_index(conn, "tst", TABLE, "status")
    assert await _indexes(conn) == {
        STATUS: ("(tenant_id, status, modified_at DESC, id)", True),
        OWNER: ("(tenant_id, owner_id, modified_at DESC, id)", True),
        f"ix_{TABLE}_tenant_id_status": ("(tenant_id, status, id)", True),
    }


@pytest.mark.db
async def test_an_index_of_the_module_with_the_same_keys_is_enough(
    conn: asyncpg.Connection,
) -> None:
    await ensure_list_index(conn, "tst", TABLE, "status")
    other = f"create index ix_other on tst.{TABLE}"
    await conn.execute(f"{other} (tenant_id, status, modified_at, id)")
    assert await ensure_list_index(conn, "tst", TABLE, "status") == STATUS
    await conn.execute(
        f"drop index tst.ix_other; {other} (tenant_id, status, modified_at desc, id)"
    )
    assert await ensure_list_index(conn, "tst", TABLE, "status") == "ix_other"
    assert await _registered(conn) == set()
    assert STATUS not in await _indexes(conn)


@pytest.mark.db
async def test_only_a_list_index_nobody_wants_goes(conn: asyncpg.Connection) -> None:
    single = await ensure_field_index(conn, "tst", TABLE, "status")
    await ensure_list_index(conn, "tst", TABLE, "status")
    await ensure_list_index(conn, "tst", TABLE, "owner_id")
    await release_unwanted_list_indexes(conn, "tst", TABLE, {"owner_id"})
    assert set(await _indexes(conn)) == await _registered(conn) == {single, OWNER}


@pytest.fixture
def every_table_is_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indexes, "_BUILD_AT_ONCE_BYTES", -1)


@asynccontextmanager
async def _connection() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(DSN)
    try:
        yield connection
    finally:
        await connection.close()


async def _save(connection: asyncpg.Connection) -> None:
    await connection.execute(
        f"insert into tst.{TABLE} (tenant_id, name) values ($1, $2)",  # noqa: S608 fixed name
        uuid4(),
        uuid4().hex,
    )


async def _until_it_waits(conn: asyncpg.Connection) -> None:
    """Until a build of the scratch table's index waits for somebody's transaction."""
    async with asyncio.timeout(30):
        while not await conn.fetchval(  # noqa: ASYNC110 only the database knows
            "select exists (select 1 from pg_stat_progress_create_index"
            " where relid = $1::regclass and phase like 'waiting%')",
            f"tst.{TABLE}",
        ):
            await asyncio.sleep(0.02)


@pytest.mark.db
@pytest.mark.usefixtures("every_table_is_large")
async def test_people_save_while_a_large_table_gets_its_index(
    conn: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    async with conn.transaction():  # like the sync
        assert await ensure_list_index(conn, "tst", TABLE, "status") == STATUS
    assert await _registered(conn) == {STATUS}
    assert await _indexes(conn) == {}
    async with _connection() as somebody, _connection() as worker, _connection() as other:
        open_save = somebody.transaction()
        await open_save.start()
        await _save(somebody)
        build = asyncio.create_task(build_waiting_indexes(worker))
        await _until_it_waits(conn)

        await conn.execute("set statement_timeout = '10s'")
        await _save(conn)  # does not wait
        assert not build.done()
        # Neither a second run nor another upgrade takes the unfinished index for a broken one.
        assert f"tst.{STATUS}" not in await build_waiting_indexes(other)
        assert await ensure_list_index(conn, "tst", TABLE, "status") == STATUS
        assert STATUS in await _indexes(conn)
        # Nor does it try to drop it: every save would wait behind that.
        assert STATUS not in caplog.text

        await open_save.commit()
        assert f"tst.{STATUS}" in await build
    assert (await _indexes(conn))[STATUS] == ("(tenant_id, status, modified_at DESC, id)", True)
    assert f"tst.{STATUS}" not in await build_waiting_indexes(conn)


@pytest.mark.db
@pytest.mark.usefixtures("every_table_is_large")
async def test_a_stopped_build_is_made_again(conn: asyncpg.Connection) -> None:
    await ensure_list_index(conn, "tst", TABLE, "status")
    await ensure_field_index(conn, "tst", TABLE, "status")
    async with _connection() as somebody, _connection() as worker:
        async with somebody.transaction():
            await _save(somebody)
            await worker.execute("set statement_timeout = '300ms'")
            assert await build_waiting_indexes(worker) == []
        assert {valid for _, valid in (await _indexes(conn)).values()} == {False}
        await worker.execute("reset statement_timeout")
        built = await build_waiting_indexes(worker)
    assert {f"tst.{STATUS}", f"tst.ix_{TABLE}_tenant_id_status"} <= set(built)
    assert await _indexes(conn) == {
        STATUS: ("(tenant_id, status, modified_at DESC, id)", True),
        f"ix_{TABLE}_tenant_id_status": ("(tenant_id, status, id)", True),
    }


@pytest.mark.db
@pytest.mark.usefixtures("every_table_is_large")
async def test_what_is_not_wanted_any_more_is_not_built(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ensure_list_index(conn, "tst", TABLE, "status")
    make_room = indexes._make_room

    async def released_first(connection: Any, index: Any) -> bool:
        async with _connection() as upgrade:
            await release_unwanted_list_indexes(upgrade, "tst", TABLE, ())
        return await make_room(connection, index)

    monkeypatch.setattr(indexes, "_make_room", released_first)
    assert f"tst.{STATUS}" not in await build_waiting_indexes(conn)
    assert await _indexes(conn) == {}


@pytest.mark.db
async def test_a_build_needs_no_transaction_around_it(conn: asyncpg.Connection) -> None:
    async with conn.transaction():
        with pytest.raises(IndexManagementError, match="without a transaction"):
            await build_waiting_indexes(conn)
