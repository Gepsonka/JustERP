"""The index-management rules, formerly SQL security-definer functions (issue #362).

``core.ensure_field_index`` and its siblings were SECURITY DEFINER functions
with their rules asserted by pgTAP
(``db/tests/019_entity_indexes_test.sql``). They are Python now
(:mod:`erp_core.metadata.indexes`); every rule those functions enforced has
a test here that fails when the rule is removed:

- field indexes: unknown tables and columns, non-sortable types, reserved
  columns and hostile identifiers are refused; a same-named index the
  registry does not list is never adopted; the registry row is written and
  removed with the index; a drop refuses unmanaged names;
- custom-field indexes: the field must be flagged ``in_filter`` (module
  field or the tenant's customization), the tenant must exist, the table
  must be an active entity table, the per-tenant quota holds, also for
  simultaneous requests; no other tenant's value is ever cast; the filters
  use the index; a failure or a busy table leaves nothing behind; the
  statistics object goes with its last index; a drop refuses unmanaged names
  and other tenants' indexes;
- the worker's orphan sweep keeps live indexes and drops orphaned ones;
  proposals are written once per pending candidate.

Each test uses a scratch ``tst`` schema and removes what it created.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from functools import partial
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.data.writes import delete, upsert
from erp_core.filters import FieldType, FilterField, compile_filter, compile_to_sql
from erp_core.metadata import indexes
from erp_core.metadata.indexes import (
    IndexManagementError,
    TableBusyError,
    custom_field_index_name,
    custom_field_stats_name,
    drop_custom_field_index,
    drop_custom_field_index_if_unused,
    drop_field_index,
    drop_orphan_custom_field_indexes,
    ensure_custom_field_index,
    ensure_field_index,
    list_custom_field_indexes,
    propose_custom_field_indexes,
)
from erp_core.testing.schema import create_entity_table

pytestmark = pytest.mark.db

TABLE = "mgidx"
ENTITY = "tst.Mgidx"


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@pytest.fixture
async def conn() -> AsyncIterator[asyncpg.Connection]:
    try:
        connection = await asyncpg.connect(_database_url())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")
    await connection.execute("create schema if not exists tst")
    await create_entity_table(connection, "tst", TABLE)
    await connection.execute(f"alter table tst.{TABLE} add column if not exists colour text")
    await connection.execute(f"alter table tst.{TABLE} add column if not exists payload jsonb")
    try:
        yield connection
    finally:
        await connection.execute(
            "delete from core.managed_index where schema_name = 'tst' and table_name = $1", TABLE
        )
        await connection.execute(
            "delete from core.custom_field_index_proposal"
            " where schema_name = 'tst' and table_name = $1",
            TABLE,
        )
        await connection.execute("delete from meta.customization where target = $1", ENTITY)
        await connection.execute("delete from meta.field where entity_key = $1", ENTITY)
        await connection.execute("delete from meta.entity where key = $1", ENTITY)
        await connection.execute(f"drop table if exists tst.{TABLE} cascade")
        await connection.close()


@asynccontextmanager
async def _scratch_tenant(conn: asyncpg.Connection) -> AsyncIterator[UUID]:
    tenant_id = uuid.uuid4()
    await conn.execute(
        "insert into core.tenant (id, name, slug) values ($1, 'Index rules', $2)",
        tenant_id,
        f"mgidx-{tenant_id.hex[:8]}",
    )
    try:
        yield tenant_id
    finally:
        await conn.execute(
            "delete from core.custom_field_index_quota where tenant_id = $1", tenant_id
        )
        await conn.execute("delete from meta.customization where tenant_id = $1", tenant_id)
        await conn.execute("delete from core.tenant where id = $1", tenant_id)


@pytest.fixture
async def tenant(conn: asyncpg.Connection) -> AsyncIterator[UUID]:
    async with _scratch_tenant(conn) as tenant_id:
        yield tenant_id


@pytest.fixture
async def neighbour(conn: asyncpg.Connection) -> AsyncIterator[UUID]:
    """A second tenant with rows in the same table."""
    async with _scratch_tenant(conn) as tenant_id:
        yield tenant_id


async def _register_entity(conn: asyncpg.Connection) -> None:
    await conn.execute(
        "insert into meta.entity (key, module, table_name, label)"
        " values ($1, 'tst', $2, 'Mgidx') on conflict (key) do nothing",
        ENTITY,
        f"tst.{TABLE}",
    )


async def _flag(
    conn: asyncpg.Connection, tenant_id: UUID, field: str, fieldtype: str = "data"
) -> None:
    await conn.execute(
        "insert into meta.customization (tenant_id, target, kind, payload)"
        " values ($1, $2, 'custom_field', jsonb_build_object("
        "'name', $3::text, 'type', $4::text, 'in_filter', true))",
        tenant_id,
        ENTITY,
        field,
        fieldtype,
    )


async def _has_index(conn: asyncpg.Connection, name: str) -> bool:
    return bool(
        await conn.fetchval(
            "select exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " where n.nspname = 'tst' and c.relname = $1 and c.relkind = 'i')",
            name,
        )
    )


async def _has_statistics(conn: asyncpg.Connection, name: str) -> bool:
    return bool(
        await conn.fetchval(
            "select exists (select 1 from pg_statistic_ext where stxname = $1)", name
        )
    )


async def _insert_values(
    conn: asyncpg.Connection, tenant_id: UUID, field: str, value: str, rows: int = 1
) -> None:
    """Rows of one tenant holding ``value`` in the custom field ``field``."""
    await conn.execute(
        f"insert into tst.{TABLE} (tenant_id, name, custom)"  # noqa: S608 fixed name
        " select $1, gen_random_uuid()::text, jsonb_build_object($2::text, $3::text)"
        " from generate_series(1, $4)",
        tenant_id,
        field,
        value,
        rows,
    )


async def _leftovers(conn: asyncpg.Connection) -> list[str]:
    """Every custom-field index and statistics object on the scratch table."""
    rows = await conn.fetch(
        "select indexrelid::regclass::text as name from pg_index"
        " where indrelid = $1::regclass and indexprs is not null"
        " union all select stxname from pg_statistic_ext where stxrelid = $1::regclass",
        f"tst.{TABLE}",
    )
    return [row["name"] for row in rows]


async def _managed(conn: asyncpg.Connection) -> list[tuple[str, str, UUID | None]]:
    rows = await conn.fetch(
        "select short_name, kind, tenant_id from core.managed_index"
        " where schema_name = 'tst' and table_name = $1 order by short_name",
        TABLE,
    )
    return [(row["short_name"], row["kind"], row["tenant_id"]) for row in rows]


# ---------------------------------------------------------------------------
# Field indexes
# ---------------------------------------------------------------------------
async def test_field_index_is_created_and_registered_once(conn: asyncpg.Connection) -> None:
    name = await ensure_field_index(conn, "tst", TABLE, "colour")
    assert name == f"ix_{TABLE}_tenant_id_colour"
    assert await _has_index(conn, name)
    assert await ensure_field_index(conn, "tst", TABLE, "colour") == name
    # One engine-wide registry row (no tenant) for the field index.
    assert await _managed(conn) == [(name, "field", None)]
    definition = await conn.fetchval("select pg_get_indexdef(to_regclass($1))", f"tst.{name}")
    assert "(tenant_id, colour, id)" in definition


@pytest.mark.parametrize(
    ("column", "message"),
    [
        ("nope", "does not exist"),
        ("payload", "non-sortable type jsonb"),
        ("tenant_id", "dedicated access-path index"),
        ("colour;drop", "invalid column identifier"),
    ],
)
async def test_field_index_refuses_bad_columns(
    conn: asyncpg.Connection, column: str, message: str
) -> None:
    with pytest.raises((IndexManagementError, ValueError), match=message):
        await ensure_field_index(conn, "tst", TABLE, column)
    assert await _managed(conn) == []


async def test_field_index_refuses_unknown_tables(conn: asyncpg.Connection) -> None:
    with pytest.raises(IndexManagementError, match=r"table tst\.nope does not exist"):
        await ensure_field_index(conn, "tst", "nope", "colour")


async def test_field_index_never_adopts_an_unmanaged_index(conn: asyncpg.Connection) -> None:
    name = f"ix_{TABLE}_tenant_id_colour"
    await conn.execute(f"create index {name} on tst.{TABLE} (colour)")
    with pytest.raises(IndexManagementError, match="already exists and is not engine-managed"):
        await ensure_field_index(conn, "tst", TABLE, "colour")
    with pytest.raises(IndexManagementError, match="not engine-managed; refusing to drop"):
        await drop_field_index(conn, "tst", TABLE, "colour")
    assert await _has_index(conn, name)


async def test_field_index_drop_removes_index_and_registry_row(conn: asyncpg.Connection) -> None:
    name = await ensure_field_index(conn, "tst", TABLE, "colour")
    assert await drop_field_index(conn, "tst", TABLE, "colour") == name
    assert not await _has_index(conn, name)
    assert await _managed(conn) == []
    with pytest.raises(IndexManagementError, match="not engine-managed"):
        await drop_field_index(conn, "tst", TABLE, "colour")


# ---------------------------------------------------------------------------
# Custom-field indexes
# ---------------------------------------------------------------------------
async def test_custom_index_needs_an_active_entity_table(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    with pytest.raises(IndexManagementError, match="is not an active entity table"):
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)


async def test_custom_index_needs_an_existing_tenant(conn: asyncpg.Connection) -> None:
    await _register_entity(conn)
    with pytest.raises(IndexManagementError, match="does not exist"):
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", uuid.uuid4())


async def test_custom_index_needs_the_field_flagged_for_the_tenant(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    with pytest.raises(IndexManagementError, match="is not flagged in_filter"):
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    await _flag(conn, tenant, "tier", "data")
    # Flagged as data, asked as int: still not flagged.
    with pytest.raises(IndexManagementError, match="is not flagged in_filter"):
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", "int", tenant)


async def test_custom_index_accepts_a_module_field_flagged_in_filter(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await conn.execute(
        "insert into meta.field"
        " (entity_key, module, fieldname, fieldtype, label, storage, in_filter)"
        " values ($1, 'tst', 'grade', 'int', 'Grade', 'custom', true)",
        ENTITY,
    )
    name = await ensure_custom_field_index(conn, "tst", TABLE, "grade", "int", tenant)
    definition = await conn.fetchval("select pg_get_indexdef(to_regclass($1))", f"tst.{name}")
    assert """JSON_VALUE(custom, 'strict $."grade"' RETURNING bigint)""" in definition


async def test_custom_index_is_partial_registered_and_has_statistics(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    assert name == custom_field_index_name(TABLE, "tier", tenant)
    assert await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant) == name
    definition = await conn.fetchval("select pg_get_indexdef(to_regclass($1))", f"tst.{name}")
    # Rows without the field stay out: most entities have it on few rows.
    assert definition.endswith(
        f"WHERE ((tenant_id = '{tenant}'::uuid) AND ((custom ->> 'tier'::text) IS NOT NULL))"
    )
    assert await _has_statistics(conn, custom_field_stats_name(TABLE, "tier"))
    assert await _managed(conn) == [(name, "custom", tenant)]


async def test_custom_index_quota_holds(conn: asyncpg.Connection, tenant: UUID) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    await _flag(conn, tenant, "region")
    await conn.execute(
        "insert into core.custom_field_index_quota (tenant_id, max_indexes) values ($1, 1)", tenant
    )
    await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    with pytest.raises(IndexManagementError, match=r"quota exceeded .* \(1 indexes\)"):
        await ensure_custom_field_index(conn, "tst", TABLE, "region", "data", tenant)
    assert not await _has_index(conn, custom_field_index_name(TABLE, "region", tenant))


async def test_long_field_names_cut_to_the_same_text_get_their_own_indexes(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    fields = [f"a_very_long_custom_field_name_for_testing_extra_long_{end}" for end in "ab"]
    for field in fields:
        await _flag(conn, tenant, field)
    names = [
        await ensure_custom_field_index(conn, "tst", TABLE, field, "data", tenant)
        for field in fields
    ]
    for field, name in zip(fields, names, strict=True):
        # Postgres would cut a longer name silently, so the catalogue must hold it as is.
        assert await _has_index(conn, name)
        assert await _has_statistics(conn, custom_field_stats_name(TABLE, field))
    for field, name in zip(fields, names, strict=True):
        assert await drop_custom_field_index(conn, "tst", TABLE, field, tenant) == name
        assert not await _has_index(conn, name)
        assert not await _has_statistics(conn, custom_field_stats_name(TABLE, field))


async def test_custom_index_is_found_by_tenant_and_field_not_by_name(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    built = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    # An index named by another scheme, as databases made before #455 hold.
    await conn.execute(f"alter index tst.{built} rename to mgidx_cf_tier_oldname")
    await conn.execute(
        "update core.managed_index set index_name = 'tst.mgidx_cf_tier_oldname',"
        " short_name = 'mgidx_cf_tier_oldname' where index_name = $1",
        f"tst.{built}",
    )
    assert (
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
        == "mgidx_cf_tier_oldname"
    )
    assert await _managed(conn) == [("mgidx_cf_tier_oldname", "custom", tenant)]
    assert (
        await drop_custom_field_index(conn, "tst", TABLE, "tier", tenant) == "mgidx_cf_tier_oldname"
    )
    assert not await _has_index(conn, "mgidx_cf_tier_oldname")


async def test_custom_index_drop_refuses_unmanaged_and_foreign_indexes(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    with pytest.raises(IndexManagementError, match="not engine-managed"):
        await drop_custom_field_index(conn, "tst", TABLE, "tier", tenant)
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    # Same field, another tenant: that tenant has no such managed index.
    with pytest.raises(IndexManagementError, match="not engine-managed"):
        await drop_custom_field_index(conn, "tst", TABLE, "tier", uuid.uuid4())
    assert await _has_index(conn, name)


async def test_statistics_go_with_the_last_custom_index(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    other = uuid.uuid4()
    await conn.execute(
        "insert into core.tenant (id, name, slug) values ($1, 'Other', $2)",
        other,
        f"mgidx-{other.hex[:8]}",
    )
    try:
        await _register_entity(conn)
        await _flag(conn, tenant, "tier")
        await _flag(conn, other, "tier")
        first = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", other)
        assert await drop_custom_field_index(conn, "tst", TABLE, "tier", tenant) == first
        assert not await _has_index(conn, first)
        assert await _has_statistics(conn, custom_field_stats_name(TABLE, "tier"))
        await drop_custom_field_index(conn, "tst", TABLE, "tier", other)
        assert not await _has_statistics(conn, custom_field_stats_name(TABLE, "tier"))
        assert await _managed(conn) == []
    finally:
        await conn.execute("delete from meta.customization where tenant_id = $1", other)
        await conn.execute("delete from core.tenant where id = $1", other)


async def test_tenants_with_ids_that_start_alike_get_their_own_indexes(
    conn: asyncpg.Connection,
) -> None:
    # UUIDv7 ids are time-ordered: tenants created within a minute start alike.
    shared = uuid.uuid4().hex[:12]
    first, second = (UUID(hex=shared + uuid.uuid4().hex[12:]) for _ in range(2))
    try:
        await _register_entity(conn)
        for tenant_id in (first, second):
            await conn.execute(
                "insert into core.tenant (id, name, slug) values ($1, 'Alike', $2)",
                tenant_id,
                f"mgidx-{tenant_id.hex}",
            )
            await _flag(conn, tenant_id, "tier")
        names = {
            tenant_id: await ensure_custom_field_index(
                conn, "tst", TABLE, "tier", "data", tenant_id
            )
            for tenant_id in (first, second)
        }
        assert names[first] != names[second]
        for tenant_id, name in names.items():
            assert await _has_index(conn, name)
            listed = await list_custom_field_indexes(conn, tenant_id)
            assert [row["name"] for row in listed] == [name]
        assert await drop_custom_field_index(conn, "tst", TABLE, "tier", second) == names[second]
        assert not await _has_index(conn, names[second])
        assert await _has_index(conn, names[first])
        assert await drop_custom_field_index(conn, "tst", TABLE, "tier", first) == names[first]
        assert not await _has_index(conn, names[first])
    finally:
        for tenant_id in (first, second):
            await conn.execute("delete from meta.customization where tenant_id = $1", tenant_id)
            await conn.execute("delete from core.tenant where id = $1", tenant_id)


async def test_the_same_field_on_two_tables_and_schemas_is_indexed_apart(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    # The twin has the table name of the first, so its index and statistics
    # names too; the other table shares the schema.
    places = [("tst", TABLE), ("tst", f"{TABLE}_other"), (f"{TABLE}_twin", TABLE)]
    entities = [ENTITY, f"{ENTITY}Other", f"{ENTITY}Twin"]
    await conn.execute(f"create schema if not exists {TABLE}_twin")
    try:
        for (schema, table), entity in zip(places, entities, strict=True):
            await create_entity_table(conn, schema, table)
            await conn.execute(
                "insert into meta.entity (key, module, table_name, label)"
                " values ($1, 'tst', $2, 'Mgidx') on conflict (key) do nothing",
                entity,
                f"{schema}.{table}",
            )
            await conn.execute(
                "insert into meta.customization (tenant_id, target, kind, payload)"
                " values ($1, $2, 'custom_field',"
                ' \'{"name": "tier", "type": "data", "in_filter": true}\')',
                tenant,
                entity,
            )
        names = [
            await ensure_custom_field_index(conn, schema, table, "tier", "data", tenant)
            for schema, table in places
        ]

        async def built() -> list[tuple[bool, bool]]:
            """Whether each place has its index and its statistics."""
            return [
                (
                    await conn.fetchval("select to_regclass($1) is not null", f"{schema}.{name}"),
                    await conn.fetchval(
                        "select exists (select 1 from pg_statistic_ext"
                        " where stxnamespace = to_regnamespace($1) and stxname = $2)",
                        schema,
                        custom_field_stats_name(table, "tier"),
                    ),
                )
                for (schema, table), name in zip(places, names, strict=True)
            ]

        assert await built() == [(True, True)] * 3
        for dropped, (schema, table) in enumerate(places):
            assert (
                await drop_custom_field_index(conn, schema, table, "tier", tenant) == names[dropped]
            )
            assert await built() == [(False, False)] * (dropped + 1) + [(True, True)] * (
                2 - dropped
            )
    finally:
        await conn.execute("delete from core.managed_index where tenant_id = $1", tenant)
        await conn.execute("delete from meta.entity where key = any($1::text[])", entities[1:])
        await conn.execute(f"drop table if exists tst.{TABLE}_other cascade")
        await conn.execute(f"drop schema if exists {TABLE}_twin cascade")


# ---------------------------------------------------------------------------
# Several tenants, several types (issue #474)
# ---------------------------------------------------------------------------
#: A value of each type Postgres can index, none of which "gold" is.
_VALUES = {"int": "7", "decimal": "7.50", "check": "true", "link": str(uuid.uuid4())}


@pytest.mark.parametrize("text_index_first", [False, True])
@pytest.mark.parametrize("fieldtype", sorted(_VALUES))
async def test_another_tenants_values_are_never_cast(
    conn: asyncpg.Connection,
    tenant: UUID,
    neighbour: UUID,
    fieldtype: str,
    text_index_first: bool,
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", fieldtype)
    await _flag(conn, neighbour, "tier", "data")
    await _insert_values(conn, tenant, "tier", _VALUES[fieldtype])
    await _insert_values(conn, neighbour, "tier", "gold")
    wanted = [(tenant, fieldtype), (neighbour, "data")]
    for tenant_id, own_type in reversed(wanted) if text_index_first else wanted:
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", own_type, tenant_id)
        await conn.execute(f"analyze tst.{TABLE}")
    # Both indexes are in place: the neighbour's writes meet the other cast's index.
    await _insert_values(conn, neighbour, "tier", "silver")
    await conn.execute(f"analyze tst.{TABLE}")
    assert len(await _managed(conn)) == 2


@pytest.mark.parametrize("fieldtype", ["data", *sorted(_VALUES)])
async def test_filters_use_the_index(
    conn: asyncpg.Connection, tenant: UUID, fieldtype: str
) -> None:
    filter_types: dict[str, FieldType] = {
        "data": "text",
        "int": "int",
        "decimal": "decimal",
        "check": "boolean",
        "link": "uuid",
    }
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", fieldtype)
    value = _VALUES.get(fieldtype, "gold")
    await _insert_values(conn, tenant, "tier", value, rows=100)
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", fieldtype, tenant)
    field = FilterField(
        name="tier", column="custom", custom_key="tier", fieldtype=filter_types[fieldtype]
    )
    predicate = compile_filter(
        {"field": "tier", "op": "=", "value": True if fieldtype == "check" else value},
        fields={"tier": field},
        tenant_id=tenant,
    )
    assert predicate is not None
    sql, bound = compile_to_sql(predicate)
    await conn.execute("set enable_seqscan = off")
    plan = await conn.fetch(
        f"explain select 1 from tst.{TABLE}"  # noqa: S608 fixed name
        f" where tenant_id = '{tenant}' and {sql}",
        *bound.values(),
    )
    assert name in "\n".join(row[0] for row in plan)


@pytest.mark.parametrize("fieldtype", ["date", "datetime", "time"])
async def test_types_postgres_cannot_index_are_refused(
    conn: asyncpg.Connection, tenant: UUID, fieldtype: str
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "due", fieldtype)
    with pytest.raises(IndexManagementError, match=f"type {fieldtype} is not indexable"):
        await ensure_custom_field_index(conn, "tst", TABLE, "due", fieldtype, tenant)
    assert (await _managed(conn), await _leftovers(conn)) == ([], [])
    # Nor does the worker suggest what an administrator could not create.
    await conn.execute(f"analyze tst.{TABLE}")
    await propose_custom_field_indexes(conn, row_threshold=0)
    assert not await conn.fetchval(
        "select exists (select 1 from core.custom_field_index_proposal where tenant_id = $1)",
        tenant,
    )


@pytest.mark.parametrize("fieldtype", ["int", "data"])
async def test_a_failed_request_leaves_nothing_behind(
    conn: asyncpg.Connection, tenant: UUID, monkeypatch: pytest.MonkeyPatch, fieldtype: str
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", fieldtype)

    async def lost(*_args: Any, **_options: Any) -> None:
        raise ConnectionError("lost")

    with monkeypatch.context() as patched:
        # The registry row is the last step before the commit.
        patched.setattr(indexes, "upsert", lost)
        with pytest.raises(ConnectionError):
            await ensure_custom_field_index(conn, "tst", TABLE, "tier", fieldtype, tenant)
    assert (await _managed(conn), await _leftovers(conn)) == ([], [])
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", fieldtype, tenant)
    assert await _managed(conn) == [(name, "custom", tenant)]


async def _has_gathered(conn: asyncpg.Connection, statistics: str) -> bool:
    return bool(
        await conn.fetchval(
            "select exists (select 1 from pg_stats_ext_exprs"
            " where statistics_name = $1 and null_frac is not null)",
            statistics,
        )
    )


async def test_an_index_outlives_a_failed_analyze(
    conn: asyncpg.Connection, tenant: UUID, neighbour: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", "int")
    await _insert_values(conn, tenant, "tier", "7")
    await _insert_values(conn, neighbour, "tier", "gold")
    await conn.execute(
        f"create statistics tst.{TABLE}_broken on (((custom ->> 'tier')::bigint)) from tst.{TABLE}"
    )
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "int", tenant)
    assert await _managed(conn) == [(name, "custom", tenant)]
    assert await conn.fetchval(
        "select indisvalid from pg_index where indexrelid = $1::regclass", f"tst.{name}"
    )
    assert f"ANALYZE of tst.{TABLE} failed" in caplog.text
    assert "gold" not in caplog.text
    assert not await _has_gathered(conn, name)
    # The same request again makes up for it, also after a crash before ANALYZE.
    await conn.execute(f"drop statistics tst.{TABLE}_broken")
    assert await ensure_custom_field_index(conn, "tst", TABLE, "tier", "int", tenant) == name
    assert await _has_gathered(conn, name)


async def test_other_tenants_write_while_the_table_is_analyzed(
    conn: asyncpg.Connection, tenant: UUID, neighbour: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", "int")
    await _insert_values(conn, tenant, "tier", "7")
    execute = asyncpg.Connection.execute
    writer = await asyncpg.connect(_database_url())
    written = []

    async def write_after_analyze(self: Any, query: str, *args: Any, **options: Any) -> str:
        status = str(await execute(self, query, *args, **options))
        if self is conn and query.startswith("ANALYZE"):
            # ANALYZE's transaction is open, so it still has every lock it took.
            assert self.is_in_transaction()
            await _insert_values(writer, neighbour, "tier", "gold")
            written.append(query)
        return status

    try:
        await writer.execute("set lock_timeout = '50ms'")
        with monkeypatch.context() as patched:
            patched.setattr(asyncpg.Connection, "execute", write_after_analyze)
            await ensure_custom_field_index(conn, "tst", TABLE, "tier", "int", tenant)
    finally:
        await writer.close()
    assert len(written) == 1


async def test_a_connection_with_an_open_transaction_is_refused(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    async with conn.transaction():
        with pytest.raises(IndexManagementError, match="without an open transaction"):
            await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    # The limit on waiting ended with the request.
    assert await conn.fetchval("show lock_timeout") == "0"
    async with conn.transaction():
        with pytest.raises(IndexManagementError, match="without an open transaction"):
            await drop_custom_field_index(conn, "tst", TABLE, "tier", tenant)


@pytest.mark.parametrize("fieldtype", ["data", "int"])
async def test_custom_fields_get_row_estimates_from_statistics(
    conn: asyncpg.Connection, tenant: UUID, neighbour: UUID, fieldtype: str
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", fieldtype)
    await _insert_values(conn, tenant, "tier", "1", rows=1990)
    await _insert_values(conn, tenant, "tier", "2", rows=10)
    if fieldtype == "int":
        # A number's statistics are the tenant's own, whatever its share of the table.
        await _insert_values(conn, neighbour, "tier", "gold", rows=6000)
    await ensure_custom_field_index(conn, "tst", TABLE, "tier", fieldtype, tenant)
    expression = indexes.custom_field_expression("tier", fieldtype, tenant)

    async def estimate(value: str) -> int:
        plan = await conn.fetchval(
            f"explain (format json) select 1 from tst.{TABLE}"  # noqa: S608 fixed values
            f" where tenant_id = '{tenant}' and {expression} = '{value}'"
        )
        return int(json.loads(plan)[0]["Plan"]["Plan Rows"])

    # ANALYZE reads every row of a table this small, so the estimates are exact;
    # without statistics Postgres guesses 0.5% (10 rows) for any value.
    assert (await estimate("1"), await estimate("2")) == (1990, 10)
    assert await estimate("3") == 1


async def test_a_number_has_the_tenants_own_statistics_and_a_text_the_shared_ones(
    conn: asyncpg.Connection, tenant: UUID, neighbour: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", "int")
    await _flag(conn, neighbour, "tier", "data")
    shared = custom_field_stats_name(TABLE, "tier")
    own = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "int", tenant)
    assert (await _has_statistics(conn, own), await _has_statistics(conn, shared)) == (True, False)
    # Common values and the expression's own; every ANALYZE would pay for more kinds.
    kinds = await conn.fetchval(
        "select stxkind::text[] from pg_statistic_ext where stxname = $1", own
    )
    assert sorted(kinds) == ["e", "m"]
    await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", neighbour)
    assert await _has_statistics(conn, shared)
    # Each goes with its own index.
    await drop_custom_field_index(conn, "tst", TABLE, "tier", neighbour)
    assert (await _has_statistics(conn, own), await _has_statistics(conn, shared)) == (True, False)
    await drop_custom_field_index(conn, "tst", TABLE, "tier", tenant)
    assert await _leftovers(conn) == []


async def test_a_busy_table_is_given_up_soon_and_nothing_changes(
    conn: asyncpg.Connection, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    monkeypatch.setattr(indexes, "_LOCK_TIMEOUT", "50ms")
    writer = await asyncpg.connect(_database_url())
    try:
        async with asyncio.timeout(60), writer.transaction():
            await _insert_values(writer, tenant, "tier", "gold")
            with pytest.raises(TableBusyError, match=rf"tst\.{TABLE} is in use .* try again"):
                await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
            assert (await _managed(conn), await _leftovers(conn)) == ([], [])
        name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
        async with asyncio.timeout(60), writer.transaction():
            await _insert_values(writer, tenant, "tier", "gold")
            with pytest.raises(TableBusyError, match="try again"):
                await drop_custom_field_index(conn, "tst", TABLE, "tier", tenant)
            # The worker's sweep leaves an orphan on a busy table to its next run.
            await conn.execute("delete from meta.customization where tenant_id = $1", tenant)
            assert await drop_orphan_custom_field_indexes(conn) == []
        assert await _managed(conn) == [(name, "custom", tenant)]
        assert await drop_orphan_custom_field_indexes(conn) == [name]
    finally:
        await writer.close()


async def test_a_deadlock_is_reported_as_a_busy_table(
    conn: asyncpg.Connection, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    execute = asyncpg.Connection.execute

    async def deadlock_at_the_statistics(self: Any, query: str, *args: Any, **options: Any) -> str:
        if query.startswith("CREATE STATISTICS"):
            raise asyncpg.DeadlockDetectedError("deadlock detected")
        return str(await execute(self, query, *args, **options))

    with monkeypatch.context() as patched:
        patched.setattr(asyncpg.Connection, "execute", deadlock_at_the_statistics)
        with pytest.raises(TableBusyError, match="try again"):
            await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    assert (await _managed(conn), await _leftovers(conn)) == ([], [])


@asynccontextmanager
async def _held_before_commit(
    monkeypatch: pytest.MonkeyPatch, request: Coroutine[Any, Any, str]
) -> AsyncIterator[tuple[asyncio.Task[str], asyncio.Event]]:
    """Run ``request`` until its transaction is about to commit, then hold it there.

    Yields its task, and the event that lets it go on. Later requests are not held.
    """
    reached, go_on = asyncio.Event(), asyncio.Event()

    async def register_and_wait(*args: Any, **options: Any) -> Any:
        row = await upsert(*args, **options)
        monkeypatch.setattr(indexes, "upsert", upsert)
        reached.set()
        await go_on.wait()
        return row

    monkeypatch.setattr(indexes, "upsert", register_and_wait)
    async with asyncio.timeout(60):
        task = asyncio.create_task(request)
        waiting = asyncio.create_task(reached.wait())
        await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        try:
            yield task, go_on
        finally:
            go_on.set()
            await task


async def test_the_registry_stays_writable_while_an_index_is_built(
    conn: asyncpg.Connection, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    field_index = await ensure_field_index(conn, "tst", TABLE, "colour")
    other = await asyncpg.connect(_database_url())
    request = ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    try:
        await other.execute("set lock_timeout = '50ms'")
        async with _held_before_commit(monkeypatch, request):
            changed = await other.execute(
                "update core.managed_index set created_at = created_at where short_name = $1",
                field_index,
            )
        assert changed == "UPDATE 1"
    finally:
        await other.close()


async def test_a_failed_drop_keeps_the_index_and_its_registration(
    conn: asyncpg.Connection, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    execute = asyncpg.Connection.execute

    async def lost_at_the_last_step(self: Any, query: str, *args: Any, **options: Any) -> str:
        if query.startswith("DROP STATISTICS"):
            raise ConnectionError("lost")
        return str(await execute(self, query, *args, **options))

    with monkeypatch.context() as patched:
        patched.setattr(asyncpg.Connection, "execute", lost_at_the_last_step)
        with pytest.raises(ConnectionError):
            await drop_custom_field_index(conn, "tst", TABLE, "tier", tenant)
    assert await _managed(conn) == [(name, "custom", tenant)]
    assert await _has_index(conn, name)


async def test_custom_index_never_adopts_an_unmanaged_index(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    name = custom_field_index_name(TABLE, "tier", tenant)
    await conn.execute(f"create index {name} on tst.{TABLE} (name)")
    with pytest.raises(IndexManagementError, match="already exists and is not engine-managed"):
        await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    assert await _managed(conn) == []
    assert await _has_index(conn, name)


async def _let_go_once_blocked(
    observer: asyncpg.Connection,
    go_on: asyncio.Event,
    waiting: asyncpg.Connection,
    request: Coroutine[Any, Any, str],
) -> str:
    """Start ``request`` on ``waiting``; set ``go_on`` once Postgres reports it blocked."""
    task = asyncio.create_task(request)
    pid = waiting.get_server_pid()
    blocked = "select cardinality(pg_blocking_pids($1)) > 0"
    async with asyncio.timeout(60):
        while not (task.done() or await observer.fetchval(blocked, pid)):
            await asyncio.wait({task}, timeout=0.01)
    go_on.set()
    return await task


@pytest.fixture
async def others() -> AsyncIterator[list[asyncpg.Connection]]:
    """Two more connections."""
    connections = [await asyncpg.connect(_database_url()) for _ in range(2)]
    try:
        yield connections
    finally:
        for connection in connections:
            await connection.close()


async def test_simultaneous_requests_for_one_field_get_the_same_index(
    conn: asyncpg.Connection,
    others: list[asyncpg.Connection],
    tenant: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    first, again = (
        ensure_custom_field_index(other, "tst", TABLE, "tier", "data", tenant) for other in others
    )
    async with _held_before_commit(monkeypatch, first) as (task, go_on):
        name = await _let_go_once_blocked(conn, go_on, others[1], again)
        assert await task == name
    assert await _managed(conn) == [(name, "custom", tenant)]


async def test_simultaneous_requests_cannot_exceed_the_quota(
    conn: asyncpg.Connection,
    others: list[asyncpg.Connection],
    tenant: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    await _flag(conn, tenant, "region")
    await conn.execute(
        "insert into core.custom_field_index_quota (tenant_id, max_indexes) values ($1, 1)", tenant
    )
    first = ensure_custom_field_index(others[0], "tst", TABLE, "tier", "data", tenant)
    second = ensure_custom_field_index(others[1], "tst", TABLE, "region", "data", tenant)
    async with _held_before_commit(monkeypatch, first) as (task, go_on):
        with pytest.raises(IndexManagementError, match="quota exceeded"):
            await _let_go_once_blocked(conn, go_on, others[1], second)
        name = await task
    assert await _managed(conn) == [(name, "custom", tenant)]


@pytest.mark.parametrize("change", ["create", "drop"])
async def test_a_change_waits_for_an_analyze_before_it_asks_for_the_table(
    conn: asyncpg.Connection,
    others: list[asyncpg.Connection],
    tenant: UUID,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Asking for the table first would hold up every write until the ANALYZE ends."""
    await _register_entity(conn)
    for field in ("tier", "region", "size"):
        await _flag(conn, tenant, field, "int")
    await _insert_values(conn, tenant, "tier", "7")
    await ensure_custom_field_index(conn, "tst", TABLE, "size", "int", tenant)
    execute = asyncpg.Connection.execute
    analyzing, second = others
    started = asyncio.Event()
    go_on = asyncio.Event()

    async def hold_the_analyze(self: Any, query: str, *args: Any, **options: Any) -> str:
        status = str(await execute(self, query, *args, **options))
        if self is analyzing and query.startswith("ANALYZE"):
            started.set()
            await go_on.wait()
        return status

    monkeypatch.setattr(asyncpg.Connection, "execute", hold_the_analyze)
    request = asyncio.create_task(
        ensure_custom_field_index(analyzing, "tst", TABLE, "tier", "int", tenant)
    )
    async with asyncio.timeout(60):
        await started.wait()
        later = asyncio.create_task(
            ensure_custom_field_index(second, "tst", TABLE, "region", "int", tenant)
            if change == "create"
            else drop_custom_field_index(second, "tst", TABLE, "size", tenant)
        )
        waits_for = "select relation::regclass::text from pg_locks where pid = $1 and not granted"
        while not later.done() and not (
            lock := await conn.fetchval(waits_for, second.get_server_pid())
        ):
            await asyncio.wait({later}, timeout=0.01)
        go_on.set()
        await asyncio.gather(request, later)
    assert lock == "core.managed_index"


# ---------------------------------------------------------------------------
# Worker maintenance: orphan sweep and proposals
# ---------------------------------------------------------------------------
async def test_orphan_sweep_keeps_live_and_drops_orphaned_indexes(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await conn.execute(
        "insert into meta.field"
        " (entity_key, module, fieldname, fieldtype, label, storage, in_list_view)"
        " values ($1, 'tst', 'colour', 'data', 'Colour', 'column', true)",
        ENTITY,
    )
    await _flag(conn, tenant, "tier")
    field_index = await ensure_field_index(conn, "tst", TABLE, "colour")
    custom_index = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    assert await drop_orphan_custom_field_indexes(conn) == []
    # The column field is deactivated: its field index is an orphan.
    await conn.execute("update meta.field set is_active = false where entity_key = $1", ENTITY)
    assert await drop_orphan_custom_field_indexes(conn) == [field_index]
    # The customization is gone: the custom index is an orphan.
    await conn.execute("delete from meta.customization where tenant_id = $1", tenant)
    assert await drop_orphan_custom_field_indexes(conn) == [custom_index]
    assert await _managed(conn) == []


async def test_orphan_sweep_drops_indexes_of_deleted_tenants(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    await conn.execute("delete from meta.customization where tenant_id = $1", tenant)
    await conn.execute("delete from core.tenant where id = $1", tenant)
    assert await drop_orphan_custom_field_indexes(conn) == [name]


async def test_proposals_are_written_once_per_pending_candidate(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    # A threshold of 0 makes the empty scratch table "big" once analysed
    # (a never-analysed table estimates -1 rows).
    await conn.execute(f"analyze tst.{TABLE}")
    assert await propose_custom_field_indexes(conn, row_threshold=0) >= 1
    assert await propose_custom_field_indexes(conn, row_threshold=0) == 0
    rows = await conn.fetch(
        "select field_name, status, fieldtype from core.custom_field_index_proposal"
        " where tenant_id = $1 and table_name = $2",
        tenant,
        TABLE,
    )
    assert [(row["field_name"], row["status"], row["fieldtype"]) for row in rows] == [
        ("tier", "pending", "data")
    ]
    # An indexed field is no longer a candidate.
    await conn.execute("delete from core.custom_field_index_proposal where tenant_id = $1", tenant)
    await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    await propose_custom_field_indexes(conn, row_threshold=0)
    assert not await conn.fetchval(
        "select exists (select 1 from core.custom_field_index_proposal"
        " where tenant_id = $1 and table_name = $2)",
        tenant,
        TABLE,
    )


# ---------------------------------------------------------------------------
# A field that is deleted, or created again with another type (issue #482)
# ---------------------------------------------------------------------------
async def test_the_index_of_a_deleted_field_goes_at_once(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    await _register_entity(conn)
    await _flag(conn, tenant, "tier")
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    drop = partial(drop_custom_field_index_if_unused, conn, "tst", TABLE, "tier", tenant)
    assert await drop() is None  # the field is there
    assert await _has_index(conn, name)
    await conn.execute("delete from meta.customization where tenant_id = $1", tenant)
    assert await drop() == name
    assert await _leftovers(conn) == []
    assert await _managed(conn) == []
    assert await drop() is None


async def test_an_index_of_another_type_is_replaced(conn: asyncpg.Connection, tenant: UUID) -> None:
    """It was returned as it is, and no filter could use it."""
    await _register_entity(conn)
    await _flag(conn, tenant, "tier", "int")
    await ensure_custom_field_index(conn, "tst", TABLE, "tier", "int", tenant)
    await conn.execute("delete from meta.customization where tenant_id = $1", tenant)
    await _flag(conn, tenant, "tier", "data")
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    definition = await conn.fetchval("select pg_get_indexdef(to_regclass($1))", f"tst.{name}")
    assert "bigint" not in definition
    listed = await list_custom_field_indexes(conn, tenant)
    assert [(item["name"], item["fieldtype"]) for item in listed] == [(name, "data")]
    assert sorted(await _leftovers(conn)) == sorted(
        [f"tst.{name}", custom_field_stats_name(TABLE, "tier")]
    )
    # The clean-up of the old field's index comes late and leaves the new one.
    assert await drop_custom_field_index_if_unused(conn, "tst", TABLE, "tier", tenant) is None


# ---------------------------------------------------------------------------
# Waiting for a busy table, and two clean-ups at once (issue #505)
# ---------------------------------------------------------------------------
@asynccontextmanager
async def _analyzed() -> AsyncIterator[None]:
    """Hold the lock on the scratch table that a running ANALYZE has."""
    other = await asyncpg.connect(_database_url())
    try:
        async with other.transaction():
            await other.execute(f"lock table tst.{TABLE} in share update exclusive mode")
            yield
    finally:
        await other.close()


async def test_a_field_index_that_is_there_does_not_wait_for_the_table(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = await ensure_field_index(conn, "tst", TABLE, "colour")
    monkeypatch.setattr(indexes, "_LOCK_TIMEOUT", "50ms")
    async with _analyzed():
        assert await ensure_field_index(conn, "tst", TABLE, "colour") == name


async def test_a_field_index_gives_up_on_a_busy_table(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(indexes, "_LOCK_TIMEOUT", "50ms")
    async with _analyzed(), conn.transaction():
        with pytest.raises(TableBusyError, match="in use by other transactions"):
            await ensure_field_index(conn, "tst", TABLE, "colour")
        # The caller's transaction is usable, and waits as long as it did before.
        assert await conn.fetchval("show lock_timeout") == "0"
    name = await ensure_field_index(conn, "tst", TABLE, "colour")
    async with _analyzed():
        with pytest.raises(TableBusyError):
            await drop_field_index(conn, "tst", TABLE, "colour")
    assert await _managed(conn) == [(name, "field", None)]


async def test_a_new_field_index_leaves_the_callers_limit_alone(conn: asyncpg.Connection) -> None:
    async with conn.transaction():
        await conn.execute("set local lock_timeout = '7s'")
        await ensure_field_index(conn, "tst", TABLE, "colour")
        assert await conn.fetchval("show lock_timeout") == "7s"
        await drop_field_index(conn, "tst", TABLE, "colour")
        assert await conn.fetchval("show lock_timeout") == "7s"


async def test_the_clean_up_goes_on_after_a_busy_table(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = await ensure_field_index(conn, "tst", TABLE, "colour")
    monkeypatch.setattr(indexes, "_LOCK_TIMEOUT", "50ms")
    async with _analyzed():
        assert name not in await drop_orphan_custom_field_indexes(conn)
    assert name in await drop_orphan_custom_field_indexes(conn)


@pytest.mark.parametrize("kind", ["custom", "field"])
async def test_two_clean_ups_at_once_both_succeed(
    conn: asyncpg.Connection, tenant: UUID, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The second one waited, found the index gone and failed."""
    if kind == "custom":
        await _register_entity(conn)
        await _flag(conn, tenant, "tier")
        name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
        await conn.execute("delete from meta.customization where tenant_id = $1", tenant)
    else:
        name = await ensure_field_index(conn, "tst", TABLE, "colour")
    reached, go_on = asyncio.Event(), asyncio.Event()

    async def delete_and_wait(*args: Any, **options: Any) -> Any:
        row = await delete(*args, **options)
        monkeypatch.setattr(indexes, "delete", delete)
        reached.set()
        await go_on.wait()
        return row

    monkeypatch.setattr(indexes, "delete", delete_and_wait)
    second = await asyncpg.connect(_database_url())
    observer = await asyncpg.connect(_database_url())
    try:
        async with asyncio.timeout(60):
            first_run = asyncio.create_task(drop_orphan_custom_field_indexes(conn))
            await reached.wait()  # the index is dropped, not yet committed
            second_run = asyncio.create_task(drop_orphan_custom_field_indexes(second))
            while not await observer.fetchval(  # noqa: ASYNC110 a waiting backend raises no event
                "select cardinality(pg_blocking_pids($1)) > 0", second.get_server_pid()
            ):
                await asyncio.sleep(0.02)
            go_on.set()
            dropped = [*await first_run, *await second_run]
    finally:
        go_on.set()
        await second.close()
        await observer.close()
    assert dropped.count(name) == 1
    assert await _managed(conn) == []


async def test_the_clean_up_drops_a_module_fields_index_of_a_deleted_tenant(
    conn: asyncpg.Connection, tenant: UUID
) -> None:
    """The module's field is still there; only the tenant is gone."""
    await _register_entity(conn)
    await conn.execute(
        "insert into meta.field"
        " (entity_key, module, fieldname, fieldtype, label, storage, in_filter)"
        " values ($1, 'tst', 'tier', 'data', 'Tier', 'custom', true)",
        ENTITY,
    )
    name = await ensure_custom_field_index(conn, "tst", TABLE, "tier", "data", tenant)
    assert name not in await drop_orphan_custom_field_indexes(conn)
    await conn.execute("delete from core.tenant where id = $1", tenant)
    assert name in await drop_orphan_custom_field_indexes(conn)
