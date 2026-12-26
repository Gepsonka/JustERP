"""The SQL that moves a module's schema to what its metadata says (ADR 0013).

Alembic's autogenerate compares the compiled tables with a database that has
the module's committed migrations, and its operations are rendered to SQL in
offline mode: Alembic never applies anything and keeps no version table. The
module migration runner (:mod:`erp_core.modules.migrations`) applies the
file.

Alembic finds the differences in tables and columns. It does not compare
CHECK constraints, index predicates or index expressions reliably, so
constraints and indexes are taken from the difference between two catalogue
snapshots instead (:mod:`erp_core.schema.snapshot`).
"""

from __future__ import annotations

import io
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import sqlalchemy as sa
from alembic.autogenerate import produce_migrations
from alembic.operations import Operations, ops
from alembic.runtime.migration import MigrationContext
from erp_core.schema import DIALECT, SchemaSnapshot, owned_schemas
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

__all__ = ["GeneratedMigration", "generate_migration"]


@dataclass(frozen=True, slots=True)
class GeneratedMigration:
    """The statements of one migration and what its reviewer must look at."""

    statements: tuple[str, ...]
    review: tuple[str, ...]


async def generate_migration(
    database_url: str,
    metadata: sa.MetaData,
    *,
    actual: Mapping[str, SchemaSnapshot],
    expected: Mapping[str, SchemaSnapshot],
) -> GeneratedMigration:
    """Generate the step from ``actual`` (the database) to ``expected`` (``metadata``).

    Both hold a snapshot of every schema that ``metadata`` owns.
    """
    engine = create_async_engine(
        sa.make_url(database_url).set(drivername="postgresql+asyncpg"), poolclass=NullPool
    )
    try:
        async with engine.connect() as connection:
            table_ops = await connection.run_sync(lambda sync: _table_operations(sync, metadata))
    finally:
        await engine.dispose()
    drops: list[ops.MigrateOperation] = []
    creates: list[tuple[bool, ops.MigrateOperation]] = []
    rule_notes: list[str] = []
    for schema in owned_schemas(metadata):
        have, want = actual[schema], expected[schema]
        schema_drops, schema_creates = _constraint_operations(metadata, schema, have, want)
        drops += schema_drops
        creates += schema_creates
        added = {
            (op.table_name, op.column.name)
            for op in table_ops
            if isinstance(op, ops.AddColumnOp) and op.schema == schema
        }
        rule_notes += _constraint_notes(metadata, schema, have, want, added)
    # Foreign keys last, over every schema: each needs the index it references.
    ordered = [operation for _, operation in sorted(creates, key=lambda item: item[0])]
    return GeneratedMigration(
        statements=tuple(_render([*drops, *table_ops, *ordered])),
        review=(*_table_notes(table_ops), *rule_notes),
    )


def _table_operations(
    connection: sa.Connection, metadata: sa.MetaData
) -> list[ops.MigrateOperation]:
    """Alembic's table and column differences, flattened, in its order."""
    schemas = owned_schemas(metadata)

    def include_name(name: str | None, kind: str, _parents: object) -> bool:
        return kind != "schema" or name in schemas

    partitions = set(connection.execute(_PARTITIONS).scalars())

    def include_object(
        item: sa.schema.SchemaItem, _name: str | None, kind: str, *_: object
    ) -> bool:
        # Stubs of other modules' tables are only there to be referenced, and
        # a partition is part of its table.
        return kind != "table" or (
            isinstance(item, sa.Table)
            and item.schema in schemas
            and item.fullname not in partitions
        )

    context = MigrationContext.configure(
        connection,
        opts={
            "include_schemas": True,
            "include_name": include_name,
            "include_object": include_object,
            "compare_type": True,
            "compare_server_default": True,
        },
    )
    script = produce_migrations(context, metadata)
    operations = list(_flatten(script.upgrade_ops_list[0].ops))
    for operation in operations:
        if isinstance(operation, ops.CreateTableOp):
            operation.columns = sorted(operation.columns, key=_create_table_order)
    return [
        operation
        for operation in operations
        if isinstance(
            operation,
            ops.CreateTableOp
            | ops.DropTableOp
            | ops.AddColumnOp
            | ops.DropColumnOp
            | ops.AlterColumnOp,
        )
    ]


_PARTITIONS: Final = sa.text(
    "SELECT n.nspname || '.' || c.relname FROM pg_catalog.pg_class c"
    " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE c.relispartition"
)


def _create_table_order(item: sa.schema.SchemaItem) -> tuple[int, str]:
    """Columns as declared, the primary key, then constraints by name.

    SQLAlchemy keeps a table's constraints in a set, so their own order
    differs from run to run.
    """
    if isinstance(item, sa.Column):
        return 0, ""
    if isinstance(item, sa.PrimaryKeyConstraint):
        return 1, ""
    return 2, str(getattr(item, "name", ""))


def _flatten(operations: Iterable[ops.MigrateOperation]) -> Iterator[ops.MigrateOperation]:
    for operation in operations:
        if isinstance(operation, ops.ModifyTableOps):
            yield from _flatten(operation.ops)
        else:
            yield operation


def _constraint_operations(
    metadata: sa.MetaData, schema: str, actual: SchemaSnapshot, expected: SchemaSnapshot
) -> tuple[list[ops.MigrateOperation], list[tuple[bool, ops.MigrateOperation]]]:
    """``(drops, creates)`` for every constraint and index that is missing, extra or different.

    Each create comes with whether it is a foreign key.

    Constraints are dropped before indexes (the order of ``kind``).
    ``CREATE TABLE`` already holds a new table's other constraints, and
    ``DROP TABLE`` takes a dropped table's constraints and indexes with it.
    """
    drops: list[ops.MigrateOperation] = []
    creates: list[tuple[bool, ops.MigrateOperation]] = []
    new_tables = expected.tables - actual.tables
    gone_tables = actual.tables - expected.tables
    for key in sorted(set(actual.items) | set(expected.items)):
        kind, table_name, name = key
        have, want = actual.items.get(key), expected.items.get(key)
        if kind not in {"constraint", "index"} or have == want:
            continue
        is_foreign_key = (want or have or "").startswith("FOREIGN KEY")
        if have is not None and (table_name not in gone_tables or is_foreign_key):
            drops.append(
                ops.DropIndexOp(name, table_name, schema=schema)
                if kind == "index"
                else ops.DropConstraintOp(name, table_name, schema=schema)
            )
        if want is None:
            continue
        table = metadata.tables[f"{schema}.{table_name}"]
        if kind == "index":
            index = next(item for item in table.indexes if item.name == name)
            creates.append((False, ops.CreateIndexOp.from_index(index)))
        elif is_foreign_key or table_name not in new_tables:
            constraint = next(item for item in table.constraints if item.name == name)
            creates.append((is_foreign_key, ops.AddConstraintOp.from_constraint(constraint)))
    return drops, creates


def _render(operations: Iterable[ops.MigrateOperation]) -> Iterator[str]:
    """Each operation as SQL, through Alembic's offline mode."""
    for operation in operations:
        buffer = io.StringIO()
        context = MigrationContext.configure(
            dialect=DIALECT, opts={"as_sql": True, "output_buffer": buffer}
        )
        Operations(context).invoke(operation)
        text = "\n".join(line.rstrip() for line in buffer.getvalue().split("\n"))
        yield from (part.strip() for part in text.split("\n\n") if part.strip())


def _table_notes(operations: Sequence[ops.MigrateOperation]) -> Iterator[str]:
    """What a generated migration cannot decide, for the person who reviews it."""
    gains_column = {op.table_name for op in operations if isinstance(op, ops.AddColumnOp)}
    creates_table = any(isinstance(op, ops.CreateTableOp) for op in operations)
    for op in operations:
        if isinstance(op, ops.DropColumnOp):
            yield f"drops column {op.table_name}.{op.column_name} and its data" + (
                "; if the field was renamed, replace the drop and the add with a RENAME"
                if op.table_name in gains_column
                else ""
            )
        elif isinstance(op, ops.DropTableOp):
            yield f"drops table {op.table_name} and its data" + (
                "; if the table was renamed, replace the drop and the create with a RENAME"
                if creates_table
                else ""
            )
        elif isinstance(op, ops.AddColumnOp):
            if not op.column.nullable and op.column.server_default is None:
                yield (
                    f"adds {op.table_name}.{op.column.name} as NOT NULL without a default:"
                    " it fails on a table with rows, so add it nullable and fill it first"
                )
        elif isinstance(op, ops.AlterColumnOp):
            yield from _altered_column_notes(op)


def _altered_column_notes(op: ops.AlterColumnOp) -> Iterator[str]:
    if op.modify_nullable is False:
        yield f"makes {op.table_name}.{op.column_name} NOT NULL: fill its empty rows first"
    if op.modify_type is not None:
        yield (
            f"changes the type of {op.table_name}.{op.column_name}: check the cast (USING)"
            " and the table rewrite"
        )


def _constraint_notes(
    metadata: sa.MetaData,
    schema: str,
    actual: SchemaSnapshot,
    expected: SchemaSnapshot,
    added: Collection[tuple[str, str]],
) -> Iterator[str]:
    """New or stricter rules on existing tables, which existing rows may break."""
    for key in sorted(expected.items):
        kind, table, name = key
        have, want = actual.items.get(key), expected.items[key]
        if kind not in {"constraint", "index"} or have == want or table not in actual.tables:
            continue
        if want.startswith(("CREATE UNIQUE INDEX", "UNIQUE")):
            yield f"makes {name} on {table} unique: it fails on duplicate rows"
            continue
        if kind == "index" or _only_widens(have, want):
            continue
        # What a foreign key references is not a column of this table.
        rule = _LITERAL.sub("", want).partition(" REFERENCES ")[0]
        columns = metadata.tables[f"{schema}.{table}"].columns.keys()
        used = {c for c in columns if re.search(rf"\b{c}\b", rule)}
        if all((table, column) in added for column in used - {"tenant_id"}):
            continue  # a column added here holds no old values
        if want.startswith("FOREIGN KEY"):
            yield f"adds the foreign key {name} on {table}: it fails on rows whose link is dangling"
        else:
            yield f"adds or changes the check {name} on {table}: it fails on rows that break it"


_LITERAL: Final = re.compile(r"'(?:[^']|'')*'")


def _only_widens(have: str | None, want: str) -> bool:
    """Whether a CHECK changed only by accepting more options."""
    if have is None:
        return False
    old, new = set(_LITERAL.findall(have)), set(_LITERAL.findall(want))
    shape = [
        re.sub(r"ARRAY\[.*?\]", "ARRAY[]", _LITERAL.sub("?", definition))
        for definition in (have, want)
    ]
    return "ARRAY[]" in shape[0] and shape[0] == shape[1] and old <= new
