"""Indexes for the lists of one status or one owner (issue #499).

How large tables get theirs is in ``test_index_builds.py``.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from erp_core.metadata import indexes
from erp_core.metadata.indexes import (
    IndexManagementError,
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
    keys = "(tenant_id, status, modified_at desc, id)"
    await conn.execute(f"drop index tst.ix_other; {other} {keys} where status is not null")
    assert await ensure_list_index(conn, "tst", TABLE, "status") == STATUS
    await conn.execute(f"drop index tst.ix_other; {other} {keys}")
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


@pytest.mark.db
async def test_an_index_with_other_keys_under_the_engines_name_is_refused(
    conn: asyncpg.Connection,
) -> None:
    await ensure_list_index(conn, "tst", TABLE, "status")
    await conn.execute(f"drop index tst.{STATUS}")
    await conn.execute(f"create index {STATUS} on tst.{TABLE} (tenant_id, status)")
    with pytest.raises(IndexManagementError, match="is not on the columns"):
        await ensure_list_index(conn, "tst", TABLE, "status")


@pytest.mark.db
async def test_a_change_waits_five_seconds_for_a_table_at_most(conn: asyncpg.Connection) -> None:
    """Every save on the table waits behind it."""
    async with indexes._short_wait(conn, TABLE):
        assert await conn.fetchval("show lock_timeout") == "5s"
