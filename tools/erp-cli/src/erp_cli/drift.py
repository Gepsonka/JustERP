"""Scratch databases built from committed migrations, and how they differ from the metadata.

The work behind ``erp db revision`` and ``erp db check`` (:mod:`erp_cli.schema`,
ADR 0013). The database behind ``DATABASE_URL`` is never read or changed: only
its server is used.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import signal
from collections.abc import AsyncIterator, Coroutine, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import asyncpg
import sqlalchemy as sa
from erp_core.db import CheckedConnection
from erp_core.kernel import KERNEL_NAME
from erp_core.kernel.schema import KERNEL_SCHEMAS
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.migrations import (
    apply_module_migrations,
    migration_files,
    read_applied,
)
from erp_core.schema import (
    PatchColumn,
    SchemaCatalog,
    SchemaError,
    SchemaSnapshot,
    check_modules,
    compile_kernel_schema,
    compile_module_schema,
    diff_snapshots,
    load_schema_catalog,
    owned_schemas,
    quote_identifier,
    read_all_schemas,
    read_index_columns,
    read_schema,
    schema_ddl,
)

from erp_cli.db import (
    apply_platform_migrations,
    database_of,
    ensure_tracking_table,
    with_database,
)

type Snapshots = Mapping[str, SchemaSnapshot]

__all__ = [
    "MigrationError",
    "ModuleDrift",
    "Snapshots",
    "apply_module",
    "changed_lines",
    "compiled_schema",
    "expected_schemas",
    "migrated_scratch",
    "missing_patch_columns",
    "own_schemas",
    "read_schemas",
    "run_with_cleanup",
    "schema_drift",
    "without_partitions",
]


class MigrationError(Exception):
    """A committed module migration that does not apply; the message names the file."""


@dataclass(frozen=True, slots=True)
class ModuleDrift:
    """What is wrong with the migrations of one module, or of the kernel (empty: all is well)."""

    #: Its own schema against its metadata (diff lines).
    own: list[str]
    #: What its migrations changed outside its own schema, beyond its patch columns.
    outside: list[str]
    #: Columns its patches declare on others' tables, but no migration adds.
    missing_patch_columns: list[PatchColumn]


def run_with_cleanup[T](work: Coroutine[Any, Any, T]) -> T:
    """``asyncio.run`` that also unwinds on SIGTERM, so the scratch database is dropped.

    Raises :class:`asyncio.CancelledError` when the signal arrived.
    """

    async def main() -> T:
        task = asyncio.current_task()
        assert task is not None  # noqa: S101 asyncio.run always creates a task
        with suppress(NotImplementedError):  # Windows has no loop signal handlers
            asyncio.get_running_loop().add_signal_handler(
                signal.SIGTERM,
                # Once: a second signal must not cancel the cleanup.
                lambda: task.cancelling() or task.cancel(),
            )
        return await work

    return asyncio.run(main())


@asynccontextmanager
async def migrated_scratch(
    database_url: str, root: Path
) -> AsyncIterator[tuple[str, asyncpg.Connection]]:
    """A throwaway database on the same server, holding the kernel's schema."""
    async with _scratch(database_url) as (scratch_url, connection):
        await apply_platform_migrations(connection, root / "db" / "migrations")
        yield scratch_url, connection


@asynccontextmanager
async def _scratch(database_url: str) -> AsyncIterator[tuple[str, asyncpg.Connection]]:
    async with _scratch_database(database_url) as scratch_url:
        connection = await asyncpg.connect(scratch_url, connection_class=CheckedConnection)
        try:
            yield scratch_url, connection
        finally:
            await connection.close()


def _scratch_suffix() -> str:
    """What tells this run's scratch database from any other's."""
    return secrets.token_hex(4)


@asynccontextmanager
async def _scratch_database(database_url: str) -> AsyncIterator[str]:
    name = f"{database_of(database_url)[:40]}_schema_{_scratch_suffix()}"
    maintenance = with_database(database_url, "postgres")
    drop = f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'
    try:
        await _execute(maintenance, f'CREATE DATABASE "{name}"')
    except asyncpg.DuplicateDatabaseError:
        raise  # not ours to drop
    except BaseException:  # cancelled: the server may have finished creating it
        await _execute(maintenance, drop)
        raise
    try:
        yield with_database(database_url, name)
    finally:
        await _execute(maintenance, drop)


async def _execute(database_url: str, statement: str) -> None:
    connection = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        await connection.execute(statement)
    finally:
        await connection.close()


async def apply_module(connection: asyncpg.Connection, module: str, root: Path) -> None:
    """Apply a module's migrations with the regular runner; name the file that fails."""
    directory = root / "modules" / module / "migrations"
    try:
        await apply_module_migrations(connection, module, directory)
    except asyncpg.PostgresError as exc:
        applied = await read_applied(connection, module)
        failed = next(file for file in migration_files(directory) if file.name not in applied)
        raise MigrationError(f"{failed.relative_to(root)} does not apply: {exc}") from exc


def own_schemas(name: str) -> tuple[str, ...]:
    """The Postgres schemas of a module, or of the kernel."""
    return KERNEL_SCHEMAS if name == KERNEL_NAME else (name,)


def compiled_schema(
    name: str, manifests: Mapping[str, ModuleManifest], catalog: SchemaCatalog
) -> sa.MetaData:
    """The tables the metadata of a module, or of the kernel, asks for."""
    if name == KERNEL_NAME:
        return compile_kernel_schema(catalog)
    return compile_module_schema(manifests[name], catalog)


async def read_schemas(connection: asyncpg.Connection, schemas: Iterable[str]) -> Snapshots:
    """Snapshot each of ``schemas``; one that does not exist is empty."""
    return {schema: await read_schema(connection, schema) for schema in schemas}


async def expected_schemas(
    connection: asyncpg.Connection, name: str, metadata: sa.MetaData, catalog: SchemaCatalog
) -> Snapshots:
    """What the metadata compiles to, as this server prints it (built and rolled back)."""
    async with _rolled_back(connection):
        for schema in owned_schemas(metadata):
            await connection.execute(f"DROP SCHEMA IF EXISTS {quote_identifier(schema)} CASCADE")
        for statement in schema_ddl(metadata):
            try:
                await connection.execute(statement)
            except (asyncpg.SyntaxOrAccessError, asyncpg.DataError) as exc:
                raise _metadata_mistake(exc, statement, name, catalog) from exc
        built = await read_schemas(connection, owned_schemas(metadata))
    return {
        schema: SchemaSnapshot(
            {
                **snapshot.items,
                **{
                    _partition_key(table): _wanted_partitions(table)
                    for table in _partitioned(metadata)
                    if table.schema == schema
                },
            }
        )
        for schema, snapshot in built.items()
    }


@asynccontextmanager
async def _rolled_back(connection: asyncpg.Connection) -> AsyncIterator[None]:
    transaction = connection.transaction()
    await transaction.start()
    try:
        yield
    finally:
        if not connection.is_closed():  # lost: its own error says so
            await transaction.rollback()


_STATEMENT_TABLE: Final = re.compile(
    r"^(?:CREATE TABLE|CREATE (?:UNIQUE )?INDEX (?P<index>\S+) ON|ALTER TABLE) (?P<table>\S+)"
)


def _metadata_mistake(
    exc: asyncpg.PostgresError, statement: str, module: str, catalog: SchemaCatalog
) -> SchemaError:
    """Blame the entity, and the check or index, whose SQL Postgres refused."""
    where = ["the kernel" if module == KERNEL_NAME else f"module {module}"]
    if match := _STATEMENT_TABLE.match(statement):
        table = match["table"].replace('"', "")
        entities = [key for key, definition in catalog.items() if definition["table"] == table]
        where += entities or [table]
        if match["index"]:
            where.append(match["index"])
        elif exc.position:
            # The last constraint that starts before the error holds it.
            before = statement[: int(exc.position)]
            where += re.findall(r"\bCONSTRAINT (\S+)", before)[-1:]
    hint = ""
    reference = re.search(r" REFERENCES \"?([a-z0-9_]+)", statement)
    if reference and isinstance(exc, asyncpg.UndefinedTableError):
        # The other module's metadata has the table, its migrations do not.
        hint = f". Run `erp db revision {reference[1]}` first"
    return SchemaError(f"{', '.join(where)}: {exc.message}{hint}")


async def missing_patch_columns(
    connection: asyncpg.Connection, columns: Sequence[PatchColumn]
) -> list[PatchColumn]:
    """The columns a module's patches declare that its migrations have not added."""
    found = await read_schemas(connection, {column.schema for column in columns})
    return [
        column
        for column in columns
        if ("column", column.table, column.name) not in found[column.schema].items
    ]


async def schema_drift(
    database_url: str, root: Path, manifests: Mapping[str, ModuleManifest], order: Sequence[str]
) -> dict[str, ModuleDrift]:
    """Migrate the kernel, then every module of ``order``, and report each one's drift.

    ``order`` is in dependency order and complete. The whole database is read
    after each step. The module's own schema must then match its metadata, and
    nothing else may have changed but the columns its patches declare. So
    every schema still matches once all modules are applied, and a later
    module that touches an earlier one is itself named. The kernel comes first,
    under the same rules, as the step from an empty database.
    """
    catalog = load_schema_catalog(root, sorted(manifests))
    patches = {
        KERNEL_NAME: list[PatchColumn](),
        **check_modules(
            {name: (manifests[name], root / "modules" / name) for name in order}, catalog
        ),
    }
    drift: dict[str, ModuleDrift] = {}
    async with _scratch(database_url) as (_, connection):
        await ensure_tracking_table(connection)
        before: Snapshots = await read_all_schemas(connection)
        for name in (KERNEL_NAME, *order):
            if name == KERNEL_NAME:
                await apply_platform_migrations(connection, root / "db" / "migrations")
                before = {**before, "extensions": _EXTENSIONS}
            else:
                await apply_module(connection, name, root)
            after = await read_all_schemas(connection)
            metadata = compiled_schema(name, manifests, catalog)
            missing = await missing_patch_columns(connection, patches[name])
            added = [column for column in patches[name] if column not in missing]
            drift[name] = ModuleDrift(
                own=changed_lines(
                    without_partitions(after, metadata),
                    await expected_schemas(connection, name, metadata, catalog),
                    qualified=name == KERNEL_NAME,
                ),
                outside=await _outside_changes(connection, name, before, after, added),
                missing_patch_columns=missing,
            )
            before = after
    return drift


#: The schema that ``db/migrations/0001_prerequisites.sql`` makes for the one
#: extension, which issue #363 removes.
_EXTENSIONS: Final = SchemaSnapshot({("object", "", "pgcrypto"): "extension"})


def changed_lines(actual: Snapshots, expected: Snapshots, *, qualified: bool) -> list[str]:
    """The differences in the schemas of ``expected``, ``qualified`` with the schema's name."""
    lines: list[str] = []
    for schema, want in expected.items():
        found = diff_snapshots(actual.get(schema, SchemaSnapshot()), want)
        lines += _with_schema(found, schema) if qualified else found
    return lines


def _with_schema(lines: Iterable[str], schema: str) -> Iterable[str]:
    for line in lines:
        sign, kind, rest = line.split(" ", 2)
        # An object of a schema, a table's part or a table: all start with their name.
        yield f"{sign} {kind} {schema}.{rest}"


def without_partitions(schemas: Snapshots, metadata: sa.MetaData) -> Snapshots:
    """``schemas`` without the partitions of the tables that ``metadata`` partitions.

    The migrations and the worker create them. Two things stay: what a
    partition has of its own (settings, another default or index), and whether
    every row has a partition. :func:`expected_schemas` asks for that: a table
    partitioned by month needs its DEFAULT partition, one partitioned by hash
    all of its partitions.
    """
    parents = {f"partition of {table.fullname}": table for table in _partitioned(metadata)}
    kept = {schema: dict[tuple[str, str, str], str]() for schema in schemas}
    bounds = {name: set[str]() for name in parents}
    for schema, snapshot in schemas.items():
        for key, text in snapshot.items.items():
            if key[2] in parents:
                bounds[key[2]].add(text)
            else:
                kept[schema][key] = text
    for name, table in parents.items():
        if found := _found_partitions(table, bounds[name]):
            kept[str(table.schema)][_partition_key(table)] = found
    return {schema: SchemaSnapshot(items) for schema, items in kept.items()}


def _partitioned(metadata: sa.MetaData) -> list[sa.Table]:
    return [
        table
        for table in metadata.tables.values()
        if table.dialect_options["postgresql"]["partition_by"]
    ]


def _partition_key(table: sa.Table) -> tuple[str, str, str]:
    """The snapshot key that stands for the partitions ``table`` cannot do without."""
    return ("object", table.name, "partitions" if _hash_count(table) else "default partition")


def _hash_count(table: sa.Table) -> int:
    """How many hash partitions ``table`` has; 0 when it is partitioned by a range."""
    return int(table.info.get("partitions", 0))


def _wanted_partitions(table: sa.Table) -> str:
    count = _hash_count(table)
    return f"all {count}" if count else "DEFAULT"


def _found_partitions(table: sa.Table, bounds: set[str]) -> str:
    count = _hash_count(table)
    if not count:
        return "DEFAULT" if "DEFAULT" in bounds else ""
    wanted = {
        f"FOR VALUES WITH (modulus {count}, remainder {remainder})" for remainder in range(count)
    }
    return _wanted_partitions(table) if bounds == wanted else f"{len(bounds & wanted)} of {count}"


async def _outside_changes(
    connection: asyncpg.Connection,
    module: str,
    before: Snapshots,
    after: Snapshots,
    added: Sequence[PatchColumn],
) -> list[str]:
    """What a module's migrations did outside its schema, beyond its patch columns.

    Each patch column must be exactly what the patch compiles to: type, NOT
    NULL, default, checks, foreign key and indexes.
    """
    others = sorted((set(before) | set(after)) - set(own_schemas(module)))
    lines = [f"- schema {schema}" for schema in others if schema not in before]
    lines += [f"+ schema {schema}" for schema in others if schema not in after]
    expected = await _with_patch_columns(connection, before, added)
    extra = await _extra_patch_indexes(connection, after, expected, added)
    for schema in others:
        now = after.get(schema, SchemaSnapshot()).items
        kept = {key: text for key, text in now.items() if (schema, *key) not in extra}
        want = expected.get(schema, SchemaSnapshot())
        lines += _with_schema(diff_snapshots(SchemaSnapshot(kept), want), schema)
    return lines


async def _with_patch_columns(
    connection: asyncpg.Connection, before: Snapshots, added: Sequence[PatchColumn]
) -> Snapshots:
    """``before`` plus the patch columns, as this server prints them (built and rolled back)."""
    if not added:
        return before
    schemas = sorted({column.schema for column in added})
    async with _rolled_back(connection):
        for column in added:
            await connection.execute(f"{_alter(column)} DROP COLUMN {_name(column)} CASCADE")
        without = await read_schemas(connection, schemas)
        for column in added:
            for statement in column.ddl:
                try:
                    await connection.execute(statement)
                except (asyncpg.SyntaxOrAccessError, asyncpg.DataError) as exc:
                    raise SchemaError(f"the patch column {column.key}: {exc}") from exc
        built = await read_schemas(connection, schemas)
    expected = dict(before)
    for schema in schemas:
        new = {
            key: text
            for key, text in built[schema].items.items()
            if key not in without[schema].items
        }
        expected[schema] = SchemaSnapshot({**before[schema].items, **new})
    return expected


def _alter(column: PatchColumn) -> str:
    return f"ALTER TABLE {quote_identifier(column.schema)}.{quote_identifier(column.table)}"


def _name(column: PatchColumn) -> str:
    return quote_identifier(column.name)


async def _extra_patch_indexes(
    connection: asyncpg.Connection,
    after: Snapshots,
    expected: Snapshots,
    added: Sequence[PatchColumn],
) -> set[tuple[str, str, str, str]]:
    """The schema and snapshot key of the hand-written indexes that only serve patch columns.

    A module may index its own columns as it likes: an index refuses no row.
    One that is unique does, and one that reads the owner's columns is the
    owner's business, so neither counts.
    """
    if not added:
        return set()
    reads = await read_index_columns(connection, sorted({column.schema for column in added}))
    extra: set[tuple[str, str, str, str]] = set()
    for column in added:
        own = {
            other.name
            for other in added
            if (other.schema, other.table) == (column.schema, column.table)
        }
        for kind, table, name in after[column.schema].items:
            if kind != "index" or table != column.table:
                continue
            # An index on a constant reads no column at all.
            columns, is_unique = reads.get((column.schema, name), (frozenset(), False))
            if (
                (kind, table, name) not in expected[column.schema].items
                and not is_unique
                and columns & own
                and columns <= own | {"tenant_id", "id"}
            ):
                extra.add((column.schema, kind, table, name))
    return extra
