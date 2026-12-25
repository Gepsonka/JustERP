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
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from alembic.autogenerate import produce_migrations
from alembic.operations import Operations, ops
from alembic.runtime.migration import MigrationContext
from erp_core.schema import SchemaSnapshot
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
    actual: SchemaSnapshot,
    expected: SchemaSnapshot,
) -> GeneratedMigration:
    """Generate the step from ``actual`` (the database) to ``expected`` (``metadata``)."""
    engine = create_async_engine(
        sa.make_url(database_url).set(drivername="postgresql+asyncpg"), poolclass=NullPool
    )
    try:
        async with engine.connect() as connection:
            table_ops = await connection.run_sync(lambda sync: _table_operations(sync, metadata))
    finally:
        await engine.dispose()
    drops, creates = _constraint_operations(metadata, actual, expected)
    return GeneratedMigration(
        statements=tuple(_render([*drops, *table_ops, *creates])),
        review=tuple(_review_notes(table_ops)),
    )


def _table_operations(
    connection: sa.Connection, metadata: sa.MetaData
) -> list[ops.MigrateOperation]:
    """Alembic's table and column differences, flattened, in its order."""
    schema = metadata.schema

    def include_name(name: str | None, kind: str, _parents: object) -> bool:
        return kind != "schema" or name == schema

    def include_object(
        item: sa.schema.SchemaItem, _name: str | None, kind: str, *_: object
    ) -> bool:
        # Stubs of other modules' tables are only there to be referenced.
        return kind != "table" or (isinstance(item, sa.Table) and item.schema == schema)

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
    metadata: sa.MetaData, actual: SchemaSnapshot, expected: SchemaSnapshot
) -> tuple[list[ops.MigrateOperation], list[ops.MigrateOperation]]:
    """``(drops, creates)`` for every constraint and index that is missing, extra or different.

    Foreign keys are dropped first and created last, around everything they
    need. ``CREATE TABLE`` already holds a new table's other constraints, and
    ``DROP TABLE`` takes a dropped table's constraints and indexes with it.
    """
    drops: list[tuple[bool, ops.MigrateOperation]] = []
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
                (
                    not have.startswith("FOREIGN KEY"),
                    ops.DropIndexOp(name, table_name, schema=metadata.schema)
                    if kind == "index"
                    else ops.DropConstraintOp(name, table_name, schema=metadata.schema),
                )
            )
        if want is None:
            continue
        table = metadata.tables[f"{metadata.schema}.{table_name}"]
        if kind == "index":
            index = next(item for item in table.indexes if item.name == name)
            creates.append((False, ops.CreateIndexOp.from_index(index)))
        elif is_foreign_key or table_name not in new_tables:
            constraint = next(item for item in table.constraints if item.name == name)
            creates.append((is_foreign_key, ops.AddConstraintOp.from_constraint(constraint)))
    return (
        [operation for _, operation in sorted(drops, key=lambda item: item[0])],
        [operation for _, operation in sorted(creates, key=lambda item: item[0])],
    )


def _render(operations: Iterable[ops.MigrateOperation]) -> Iterator[str]:
    """Each operation as SQL, through Alembic's offline mode."""
    for operation in operations:
        buffer = io.StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer}
        )
        Operations(context).invoke(operation)
        text = "\n".join(line.rstrip() for line in buffer.getvalue().splitlines())
        yield from (part.strip() for part in text.split("\n\n") if part.strip())


def _review_notes(operations: Sequence[ops.MigrateOperation]) -> Iterator[str]:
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
