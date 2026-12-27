"""The kernel's own table definitions and what is derived from them (issue #365, ADR 0013)."""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
import sqlalchemy as sa
import yaml
from erp_core import tables
from erp_core.data import Table
from erp_core.data.tenant_sql import (
    ENTITY_COLUMNS,
    GLOBAL_TABLES,
    MEMBER_TABLES,
    TENANT_KEY_COLUMNS,
)
from erp_core.data.writes.expressions import WriteError
from erp_core.kernel.schema import KERNEL_METADATA, KERNEL_SCHEMAS
from erp_core.kernel.schema.queue import KERNEL_QUEUES
from erp_core.kernel.schema.writes import kernel_table
from erp_core.modules.manifest import ModuleManifest
from erp_core.permissions import RIGHTS
from erp_core.queue import create_queue
from erp_core.schema import (
    SchemaSnapshot,
    compile_kernel_schema,
    compile_module_schema,
    diff_snapshots,
    load_schema_catalog,
    read_index_columns,
    read_schema,
    schema_ddl,
)
from erp_core.testing.schema import create_entity_table

REPO_ROOT = Path(__file__).resolve().parents[3]
ADMIN_DSN = os.environ.get("DATABASE_URL", "")


@pytest.fixture(scope="module")
def compiled() -> sa.MetaData:
    return compile_kernel_schema(load_schema_catalog(REPO_ROOT, []))


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------
def test_the_kernel_holds_its_definitions_and_its_entities(compiled: sa.MetaData) -> None:
    entities = {"core.comment", "core.company", "core.tax_settings", "core.user_view_settings"}
    assert set(compiled.tables) == set(KERNEL_METADATA.tables) | entities
    assert not entities & set(KERNEL_METADATA.tables)
    assert {table.schema for table in compiled.tables.values()} == set(KERNEL_SCHEMAS)


def test_kernel_names_repeat_their_table(compiled: sa.MetaData) -> None:
    """``<kind>_<table>_<what>``; the standard constraints of an entity are ``<table>_<what>``."""
    names = [
        (table, str(name))
        for table in compiled.tables.values()
        for name in (
            *(constraint.name for constraint in table.constraints),
            *(index.name for index in table.indexes),
        )
    ]
    odd = [
        f"{table.fullname}: {name}"
        for table, name in names
        if not re.match(rf"((pk|fk|uq|ck|ix|ux)_)?{table.name}(_|$)", name)
    ]
    assert odd == []


def test_every_right_has_a_column() -> None:
    columns = KERNEL_METADATA.tables["meta.permission"].c.keys()
    flags = [name.removeprefix("can_") for name in columns if name.startswith("can_")]
    assert sorted(flags) == sorted(RIGHTS)


def test_the_guard_knows_which_kernel_tables_have_no_tenant(compiled: sa.MetaData) -> None:
    """The tenant guard's lists are what the definitions say."""
    without = {name for name, table in compiled.tables.items() if "tenant_id" not in table.c}
    listed = GLOBAL_TABLES | set(MEMBER_TABLES) | set(TENANT_KEY_COLUMNS)
    in_queue = {name for name in without if name.startswith("queue.")}
    assert without - in_queue == listed - {"migrations.platform_migrations"}


def test_the_seeded_queues_are_the_defined_ones() -> None:
    seed = (REPO_ROOT / "db" / "migrations" / "0004_seed.sql").read_text()
    statement = seed[seed.index("INSERT INTO queue.queues") :]
    assert re.findall(r"\('(\w+)'\)", statement) == list(KERNEL_QUEUES)


# ---------------------------------------------------------------------------
# The write layer's tables
# ---------------------------------------------------------------------------
def test_write_tables_have_every_column_and_the_key(compiled: sa.MetaData) -> None:
    for name, definition in compiled.tables.items():
        if name in ENTITY_COLUMNS:  # written for one entity, never as a whole
            with pytest.raises(WriteError, match="say which one"):
                kernel_table(name)
            continue
        table = kernel_table(name)
        columns = set(definition.c.keys())
        keyed_by_tenant = table.key == ("tenant_id",)
        assert table.columns | {"tenant_id"} == columns | {"tenant_id"}, name
        assert table.tenant_column == ("tenant_id" if "tenant_id" in columns else None), name
        primary = [column.name for column in definition.primary_key]
        if primary and not keyed_by_tenant:
            assert list(table.key) == [column for column in primary if column != "tenant_id"], name


@pytest.mark.parametrize(
    ("table", "key"),
    [
        (tables.TENANT, ("id",)),
        (tables.TENANT_MEMBER, ("user_id",)),
        (tables.CHANGE_LOG, ("id", "created_at")),
        # No primary key: the definition names one.
        (tables.USER_ROLE, ("user_id", "role_id", "granted_via_profile_id")),
        (tables.ROLE_PROFILE_ROLE, ("profile_id", "role_id")),
        (kernel_table("meta.tenant_sample_seed"), ("tenant_id",)),
        (kernel_table("events.schedule_state"), ("schedule",)),
        (tables.USER_VIEW_SETTINGS, ("id",)),
    ],
)
def test_write_keys(table: Table, key: tuple[str, ...]) -> None:
    assert table.key == key


# ---------------------------------------------------------------------------
# On a database
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture
async def connection() -> AsyncIterator[asyncpg.Connection]:
    """A connection whose changes, a scratch schema ``t365`` included, are rolled back."""
    conn = await asyncpg.connect(ADMIN_DSN)
    transaction = conn.transaction()
    await transaction.start()
    try:
        await conn.execute("CREATE SCHEMA t365")
        yield conn
    finally:
        await transaction.rollback()
        await conn.close()


@pytest.mark.db
async def test_a_new_queue_has_the_tables_of_the_kernels(connection: asyncpg.Connection) -> None:
    await create_queue(connection, "t365")
    await create_queue(connection, "t365")  # again: nothing to do
    found = await read_schema(connection, "queue")

    def shape(queue: str) -> dict[tuple[str, ...], str]:
        return {
            tuple(part.replace(queue, "<queue>") for part in key): text
            for key, text in found.items.items()
            if queue in key[1] or queue in key[2]
        }

    assert len(shape("t365")) > 10
    assert shape("t365") == shape("default")


@pytest.mark.db
async def test_scratch_tables_have_the_generated_shape(connection: asyncpg.Connection) -> None:
    """The test helper and the compiler start from one definition."""
    await create_entity_table(connection, "t365", "tax_settings", singleton=True)
    await create_entity_table(connection, "t365", "tax_settings", singleton=True)
    scratch = await read_schema(connection, "t365")
    kernel = await read_schema(connection, "core")
    expected = {
        key: text.replace(" ON core.", " ON t365.")
        for key, text in kernel.items.items()
        if key[1] == "tax_settings" and key[2] != "provider"
    }
    assert scratch.items == expected


_PARENT = """\
entity: Doc
module: t365
table: t365.doc
label: Doc
fields:
  - { name: lines, type: table, target: t365.Line }
"""
_CHILD = "entity: Line\nmodule: t365\ntable: t365.line\nlabel: Line\nis_child: true\nfields: []\n"
_LEDGER = """\
entity: Entry
module: t365
table: t365.entry
label: Entry
ledger: { dimensions: [bin], amounts: [qty] }
fields:
  - { name: bin, type: data }
  - { name: qty, type: quantity }
"""


@pytest.mark.db
async def test_scratch_child_and_ledger_tables_have_the_compiled_shape(
    connection: asyncpg.Connection,
) -> None:
    """Parent key, posting links, source index and all: what a module's tables have."""
    catalog = {
        f"t365.{data['entity']}": data for data in map(yaml.safe_load, (_PARENT, _CHILD, _LEDGER))
    }
    compiled = compile_module_schema(ModuleManifest(name="t365", version="1.0.0"), catalog)

    async def shape() -> dict[tuple[str, str, str], str]:
        items = (await read_schema(connection, "t365")).items
        fields = {"bin", "qty", "ck_entry_qty_finite"}
        return {
            key: text
            for key, text in items.items()
            if key[1] in {"line", "entry"} and key[2] not in fields
        }

    await connection.execute("DROP SCHEMA t365")
    for statement in schema_ddl(compiled):
        await connection.execute(statement)
    expected = await shape()
    assert "ON DELETE CASCADE" in expected["constraint", "line", "fk_line_parent_id"]
    await connection.execute("DROP SCHEMA t365 CASCADE; CREATE SCHEMA t365")
    await create_entity_table(connection, "t365", "doc")
    await create_entity_table(connection, "t365", "line", parent="doc")
    await create_entity_table(connection, "t365", "entry", ledger=True)
    assert await shape() == expected


_TABLE = "CREATE TABLE t365.a (id int, name text);"
_FUNCTION = "CREATE FUNCTION t365.f() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';"
_TRIGGER = f"{_TABLE}{_FUNCTION}CREATE TRIGGER t AFTER INSERT ON t365.a EXECUTE FUNCTION t365.f()"
_POLICY = f"{_TABLE}CREATE POLICY p ON t365.a USING (id > 0)"
_PARTITIONED = (
    "CREATE TABLE t365.p (a int) PARTITION BY RANGE (a);"
    "CREATE TABLE t365.p1 PARTITION OF t365.p FOR VALUES FROM (1) TO (2);"
)

#: The same object by name, changed in what it does.
CHANGED = {
    "a view": (
        "CREATE VIEW t365.v AS SELECT 1 AS a",
        "CREATE OR REPLACE VIEW t365.v AS SELECT 2 AS a",
    ),
    "a function's body": (_FUNCTION, "CREATE OR REPLACE " + _FUNCTION[7:].replace("NEW", "OLD")),
    "a function's rights": (_FUNCTION, "ALTER FUNCTION t365.f() SECURITY DEFINER"),
    "a trigger": (
        _TRIGGER,
        (
            "DROP TRIGGER t ON t365.a; CREATE TRIGGER t BEFORE INSERT ON t365.a"
            " EXECUTE FUNCTION t365.f()"
        ),
    ),
    "a trigger's state": (_TRIGGER, "ALTER TABLE t365.a DISABLE TRIGGER t"),
    "a policy": (_POLICY, "ALTER POLICY p ON t365.a USING (true)"),
    "a policy's roles": (_POLICY, "ALTER POLICY p ON t365.a TO CURRENT_USER"),
    "a sequence": ("CREATE SEQUENCE t365.s", "ALTER SEQUENCE t365.s INCREMENT 2"),
    "an enum": (
        "CREATE TYPE t365.e AS ENUM ('a', 'b')",
        "ALTER TYPE t365.e RENAME VALUE 'a' TO 'c'",
    ),
    "a domain": ("CREATE DOMAIN t365.d AS text", "ALTER DOMAIN t365.d ADD CHECK (value <> '')"),
    "a domain's check": (
        "CREATE DOMAIN t365.d AS text CONSTRAINT c CHECK (value <> '')",
        (
            "ALTER DOMAIN t365.d DROP CONSTRAINT c;"
            "ALTER DOMAIN t365.d ADD CONSTRAINT c CHECK (value <> 'x')"
        ),
    ),
    "a materialized view": (
        "CREATE MATERIALIZED VIEW t365.v AS SELECT 1 AS a",
        "DROP MATERIALIZED VIEW t365.v; CREATE MATERIALIZED VIEW t365.v AS SELECT 2 AS a",
    ),
    "a policy's command": (
        f"{_TABLE}CREATE POLICY p ON t365.a FOR SELECT USING (id > 0)",
        "DROP POLICY p ON t365.a; CREATE POLICY p ON t365.a FOR DELETE USING (id > 0)",
    ),
    "a table that is lost in a crash": (_TABLE, "ALTER TABLE t365.a SET UNLOGGED"),
    "row level security": (_TABLE, "ALTER TABLE t365.a ENABLE ROW LEVEL SECURITY"),
    "row level security for the owner": (_TABLE, "ALTER TABLE t365.a FORCE ROW LEVEL SECURITY"),
    "a generated column": (
        "CREATE TABLE t365.a (n int DEFAULT 1)",
        ("ALTER TABLE t365.a DROP n;ALTER TABLE t365.a ADD n int GENERATED ALWAYS AS (1) STORED"),
    ),
    "an identity column": (
        "CREATE TABLE t365.a (n int GENERATED ALWAYS AS IDENTITY)",
        "ALTER TABLE t365.a ALTER n SET GENERATED BY DEFAULT",
    ),
    # What a failed CREATE INDEX CONCURRENTLY leaves; here, one no partition has yet.
    "an index that is not valid": (
        f"{_PARTITIONED}CREATE INDEX i ON t365.p (a)",
        "DROP INDEX t365.i; CREATE INDEX i ON ONLY t365.p (a)",
    ),
    "a partition key": (
        "CREATE TABLE t365.p (a int, b int) PARTITION BY RANGE (a)",
        "DROP TABLE t365.p; CREATE TABLE t365.p (a int, b int) PARTITION BY RANGE (b)",
    ),
    "a composite type": (
        "CREATE TYPE t365.c AS (a text)",
        "ALTER TYPE t365.c ALTER ATTRIBUTE a TYPE int",
    ),
    "a rule": (
        f"{_TABLE}CREATE RULE r AS ON DELETE TO t365.a DO INSTEAD NOTHING",
        "CREATE OR REPLACE RULE r AS ON DELETE TO t365.a WHERE id > 1 DO INSTEAD NOTHING",
    ),
    "a partition's bound": (
        _PARTITIONED,
        (
            "ALTER TABLE t365.p DETACH PARTITION t365.p1;"
            "ALTER TABLE t365.p ATTACH PARTITION t365.p1 FOR VALUES FROM (1) TO (3)"
        ),
    ),
}


@pytest.mark.db
@pytest.mark.parametrize("change", CHANGED)
async def test_a_snapshot_holds_what_an_object_does(
    connection: asyncpg.Connection, change: str
) -> None:
    create, alter = CHANGED[change]
    await connection.execute(create)
    before = await read_schema(connection, "t365")
    assert diff_snapshots(before, await read_schema(connection, "t365")) == []
    await connection.execute(alter)
    lines = diff_snapshots(before, await read_schema(connection, "t365"))
    assert [line[0] for line in lines] == ["-", "+"], lines
    assert not any("\n" in line for line in lines)


@pytest.mark.db
async def test_a_snapshot_holds_what_a_range_type_is_of(connection: asyncpg.Connection) -> None:
    await connection.execute("CREATE TYPE t365.r AS RANGE (subtype = int)")
    before = await read_schema(connection, "t365")
    # Its constructor functions change with it, so there are more lines than one.
    await connection.execute("DROP TYPE t365.r; CREATE TYPE t365.r AS RANGE (subtype = date)")
    lines = diff_snapshots(before, await read_schema(connection, "t365"))
    assert {"- object r: range type integer", "+ object r: range type date"} <= set(lines)


@pytest.mark.db
async def test_a_partition_shows_only_what_it_has_of_its_own(
    connection: asyncpg.Connection,
) -> None:
    await connection.execute(
        "CREATE TABLE t365.log (id int PRIMARY KEY, note text CHECK (note <> ''))"
        " PARTITION BY RANGE (id);"
        "CREATE INDEX ix_log_note ON t365.log (note);"
        "CREATE TABLE t365.log_rest PARTITION OF t365.log DEFAULT"
    )

    async def of_partition() -> dict[tuple[str, str], str]:
        items = (await read_schema(connection, "t365")).items
        return {(key[0], key[2]): text for key, text in items.items() if key[1] == "log_rest"}

    alone = {("object", "partition of t365.log"): "DEFAULT"}
    assert await of_partition() == alone
    await connection.execute(
        "ALTER TABLE t365.log_rest ALTER note SET DEFAULT 'x';"
        "ALTER TABLE t365.log_rest ADD CONSTRAINT ck CHECK (id < 9);"
        "CREATE INDEX ix ON t365.log_rest (note, id);"
        "ALTER TABLE t365.log_rest ENABLE ROW LEVEL SECURITY"
    )
    changed = await of_partition()
    assert set(changed) == {
        *alone,
        ("column", "note"),
        ("constraint", "ck"),
        ("index", "ix"),
        ("object", "partition settings"),
    }
    assert changed["object", "partition of t365.log"] == "DEFAULT"
    assert changed["object", "partition settings"] == "ROW LEVEL SECURITY"


@pytest.mark.db
async def test_an_extension_is_one_object(connection: asyncpg.Connection) -> None:
    before = await read_schema(connection, "t365")
    assert before == SchemaSnapshot()
    await connection.execute("CREATE EXTENSION hstore SCHEMA t365")
    after = await read_schema(connection, "t365")
    assert after.items == {("object", "", "hstore"): "extension"}


@pytest.mark.db
async def test_index_columns_are_what_the_index_reads(connection: asyncpg.Connection) -> None:
    await connection.execute(
        "CREATE TABLE t365.a (a text, b text, c text);"
        "CREATE INDEX plain ON t365.a (a);"
        "CREATE UNIQUE INDEX expression ON t365.a (a, lower(b)) INCLUDE (c);"
        "CREATE INDEX a_b ON t365.a (b) WHERE c = 'a'"
    )
    assert await read_index_columns(connection, ["t365"]) == {
        ("t365", "plain"): (frozenset("a"), False),
        ("t365", "expression"): (frozenset("abc"), True),
        ("t365", "a_b"): (frozenset("bc"), False),
    }
