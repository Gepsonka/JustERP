"""Index management helpers tests (issue #173, ADR 0006).

Pure naming/decision tests run everywhere; tests that touch core.* index
functions need a live local database and are marked @pytest.mark.db. Each
database test uses a scratch ``tst`` table and removes everything it
creates, so the shared local database stays clean for other suites.
"""

from __future__ import annotations

import os
import uuid
from uuid import UUID

import asyncpg
import pytest
from erp_core.metadata.indexes import (
    INDEXABLE_METADATA_TYPES,
    custom_field_index_name,
    custom_field_stats_name,
    drop_custom_field_index,
    drop_field_index,
    drop_orphan_custom_field_indexes,
    ensure_custom_field_index,
    ensure_field_index,
    field_index_name,
    field_needs_index,
    list_custom_field_indexes,
    propose_custom_field_indexes,
    tenant_suffix,
    validate_identifier,
)


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")


async def _connect() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(_database_url())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


def test_validate_identifier_accepts_safe_names() -> None:
    assert validate_identifier("customer", "table") == "customer"
    assert validate_identifier("_tst", "table") == "_tst"
    assert validate_identifier("a1_b2", "column") == "a1_b2"


@pytest.mark.parametrize(
    "value", ["", "Customer", "a-b", "a b", "a;b", "a.b", "select;", "äöü", "0abc"]
)
def test_validate_identifier_rejects_hostile_names(value: str) -> None:
    with pytest.raises(ValueError, match="invalid table identifier"):
        validate_identifier(value, "table")


def test_tenant_suffix_is_first_eight_hex() -> None:
    tenant = UUID("a1b2c3d4-e5f6-7890-abcd-ef1234567890")
    assert tenant_suffix(tenant) == "a1b2c3d4"


def test_naming_vectors_match_sql_helpers() -> None:
    # Shared vectors with supabase/tests/019_entity_indexes_test.sql: the
    # Python and SQL helpers must produce byte-identical names.
    assert field_index_name("sales_order_item", "posting_date") == (
        "ix_sales_order_item_tenant_id_posting_date"
    )
    assert (
        custom_field_index_name("customer", "tier", UUID("a1b2c3d4-e5f6-7890-abcd-ef1234567890"))
        == "customer_cf_tier_a1b2c3d4"
    )
    assert custom_field_stats_name("customer", "tier") == "customer_tier_cfstats"


def test_field_index_name_truncates_long_names_deterministically() -> None:
    long_table = "a_very_long_table_name_for_testing_hash_truncation"
    name = field_index_name(long_table, "another_long_column_name_for_testing")
    assert len(name.encode("utf-8")) <= 63
    assert name == field_index_name(long_table, "another_long_column_name_for_testing")
    assert name.startswith("ix_a_very_long_table_name")


def test_custom_field_index_name_rejects_over_long_names() -> None:
    with pytest.raises(ValueError, match="exceeds 63 bytes"):
        custom_field_index_name(
            "sales_order_item",
            "a_very_long_custom_field_name_for_testing",
            UUID("a1b2c3d4-e5f6-7890-abcd-ef1234567890"),
        )


def test_field_needs_index_matches_the_checklist() -> None:
    assert field_needs_index(
        storage="column",
        fieldtype="data",
        in_list_view=True,
        in_filter=False,
        in_search=False,
    )
    assert field_needs_index(
        storage="column",
        fieldtype="data",
        in_list_view=False,
        in_filter=True,
        in_search=False,
    )
    assert field_needs_index(
        storage="column",
        fieldtype="int",
        in_list_view=False,
        in_filter=False,
        in_search=True,
    )
    assert not field_needs_index(
        storage="column",
        fieldtype="data",
        in_list_view=False,
        in_filter=False,
        in_search=False,
    )
    assert not field_needs_index(
        storage="custom",
        fieldtype="data",
        in_list_view=True,
        in_filter=False,
        in_search=False,
    )
    assert not field_needs_index(
        storage="column",
        fieldtype="json",
        in_list_view=True,
        in_filter=False,
        in_search=False,
    )
    assert not field_needs_index(
        storage="column",
        fieldtype="table",
        in_list_view=True,
        in_filter=False,
        in_search=False,
    )


def test_indexable_types_cover_the_filter_compilation_map() -> None:
    # Every type the API filter compiler handles must have an index path.
    assert (
        frozenset(
            {
                "data",
                "text",
                "long_text",
                "rich_text",
                "select",
                "attachment",
                "image",
                "int",
                "decimal",
                "currency",
                "percent",
                "quantity",
                "check",
                "date",
                "datetime",
                "time",
                "link",
            }
        )
        == INDEXABLE_METADATA_TYPES
    )


async def test_wrappers_reject_reserved_columns_before_any_io() -> None:
    # Reserved columns fail in Python validation: no connection is touched.
    with pytest.raises(ValueError, match="dedicated access-path index"):
        await ensure_field_index(None, "tst", "t", "tenant_id")


async def _has_index(conn: asyncpg.Connection, schema: str, name: str) -> bool:
    exists = await conn.fetchval(
        "select exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = $1 and c.relname = $2 and c.relkind = 'i')",
        schema,
        name,
    )
    return bool(exists)


@pytest.mark.db
async def test_ensure_and_drop_field_index_round_trip() -> None:
    conn = await _connect()
    try:
        await conn.execute("create schema if not exists tst")
        await conn.execute("select core.create_entity_table('tst', 'pyidx', false)")
        await conn.execute("alter table tst.pyidx add column if not exists colour text")
        name = await ensure_field_index(conn, "tst", "pyidx", "colour")
        assert name == "ix_pyidx_tenant_id_colour"
        assert await _has_index(conn, "tst", name)
        # Idempotent: the second call returns the same name.
        assert await ensure_field_index(conn, "tst", "pyidx", "colour") == name
        assert await drop_field_index(conn, "tst", "pyidx", "colour") == name
        assert not await _has_index(conn, "tst", name)
    finally:
        await conn.execute("drop table if exists tst.pyidx")
        await conn.execute(
            "delete from core.managed_index where schema_name = 'tst' and table_name = 'pyidx'"
        )
        await conn.close()


@pytest.mark.db
async def test_custom_field_index_lifecycle() -> None:
    conn = await _connect()
    tenant_id = uuid.uuid4()
    try:
        await conn.execute("create schema if not exists tst")
        await conn.execute("select core.create_entity_table('tst', 'pycf', false)")
        await conn.execute(
            "insert into core.tenant (id, name, slug) values ($1, 'Py CF', $2)",
            tenant_id,
            f"pycf-{tenant_id.hex[:8]}",
        )
        await conn.execute(
            "insert into meta.entity (key, module, table_name, label)"
            " values ('tst.Pycf', 'tst', 'tst.pycf', 'Pycf')"
            " on conflict (key) do nothing"
        )
        await conn.execute(
            "insert into meta.customization (tenant_id, target, kind, payload)"
            " values ($1, 'tst.Pycf', 'custom_field',"
            ' \'{"name": "tier", "type": "data", "in_filter": true}\')',
            tenant_id,
        )
        name = await ensure_custom_field_index(conn, "tst", "pycf", "tier", "data", tenant_id)
        assert name == f"pycf_cf_tier_{tenant_id.hex[:8]}"
        assert await _has_index(conn, "tst", name)
        listed = await list_custom_field_indexes(conn, tenant_id)
        assert [row["name"] for row in listed] == [name]
        # The worker sweep keeps flagged fields ...
        assert await drop_orphan_custom_field_indexes(conn) == []
        # ... and drops the index once the customization is gone.
        await conn.execute(
            "delete from meta.customization where tenant_id = $1 and payload ->> 'name' = 'tier'",
            tenant_id,
        )
        assert await drop_orphan_custom_field_indexes(conn) == [name]
        assert not await _has_index(conn, "tst", name)
        with pytest.raises(asyncpg.PostgresError, match="not engine-managed"):
            await drop_custom_field_index(conn, "tst", "pycf", "tier", tenant_id)
    finally:
        await conn.execute("delete from meta.customization where tenant_id = $1", tenant_id)
        await conn.execute(
            "delete from core.managed_index where schema_name = 'tst' and table_name = 'pycf'"
        )
        await conn.execute(f"drop index if exists tst.pycf_cf_tier_{tenant_id.hex[:8]}")
        await conn.execute("drop table if exists tst.pycf")
        await conn.execute("delete from meta.entity where key = 'tst.Pycf'")
        await conn.execute("delete from core.tenant where id = $1", tenant_id)
        await conn.close()


@pytest.mark.db
async def test_propose_custom_field_indexes_skips_small_tables() -> None:
    conn = await _connect()
    try:
        # Small scratch tables stay below any realistic threshold.
        inserted = await propose_custom_field_indexes(conn, row_threshold=10**12)
        assert inserted == 0
        with pytest.raises(ValueError, match="non-negative"):
            await propose_custom_field_indexes(conn, row_threshold=-1)
    finally:
        await conn.close()
