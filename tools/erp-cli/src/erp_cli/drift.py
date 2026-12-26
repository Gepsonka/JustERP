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
from collections.abc import AsyncIterator, Coroutine, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import asyncpg
import yaml
from erp_core.db import CheckedConnection
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.migrations import (
    apply_module_migrations,
    ensure_migrations_table,
    migration_files,
    read_applied,
)
from erp_core.schema import (
    EntityCatalog,
    SchemaError,
    SchemaSnapshot,
    check_module_links,
    compile_module_schema,
    diff_snapshots,
    load_entity_catalog,
    quote_identifier,
    read_all_schemas,
    read_schema,
    schema_ddl,
)
from erp_core.schema.fields import is_stored

from erp_cli.db import apply_platform_migrations, database_of, with_database

__all__ = [
    "MigrationError",
    "ModuleDrift",
    "apply_module",
    "expected_schema",
    "migrated_scratch",
    "missing_patch_columns",
    "run_with_cleanup",
    "schema_drift",
]


class MigrationError(Exception):
    """A committed module migration that does not apply; the message names the file."""


@dataclass(frozen=True, slots=True)
class ModuleDrift:
    """What is wrong with one module's migrations (diff lines, empty when all is well)."""

    #: The module's own schema against its metadata; ``None``: not compared.
    own: list[str] | None
    #: What its migrations changed outside its own schema, beyond its patch columns.
    outside: list[str]
    #: Columns its patches declare on others' tables, but no migration adds.
    missing_patch_columns: list[str]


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
    """A throwaway database on the same server, holding the platform schema."""
    async with _scratch_database(database_url) as scratch_url:
        connection = await asyncpg.connect(scratch_url, connection_class=CheckedConnection)
        try:
            await apply_platform_migrations(connection, root / "db" / "migrations")
            await ensure_migrations_table(connection)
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


async def expected_schema(
    connection: asyncpg.Connection, manifest: ModuleManifest, catalog: EntityCatalog
) -> SchemaSnapshot:
    """What the metadata compiles to, as this server prints it (built and rolled back)."""
    transaction = connection.transaction()
    await transaction.start()
    try:
        await connection.execute(f"DROP SCHEMA IF EXISTS {quote_identifier(manifest.name)} CASCADE")
        for statement in schema_ddl(compile_module_schema(manifest, catalog)):
            try:
                await connection.execute(statement)
            except (asyncpg.SyntaxOrAccessError, asyncpg.DataError) as exc:
                raise _metadata_mistake(exc, statement, manifest.name, catalog) from exc
        return await read_schema(connection, manifest.name)
    finally:
        if not connection.is_closed():  # lost: its own error says so
            await transaction.rollback()


_STATEMENT_TABLE: Final = re.compile(
    r"^(?:CREATE TABLE|CREATE (?:UNIQUE )?INDEX (?P<index>\S+) ON|ALTER TABLE) (?P<table>\S+)"
)


def _metadata_mistake(
    exc: asyncpg.PostgresError, statement: str, module: str, catalog: EntityCatalog
) -> SchemaError:
    """Blame the entity, and the check or index, whose SQL Postgres refused."""
    where = [f"module {module}"]
    if match := _STATEMENT_TABLE.match(statement):
        table = match["table"].replace('"', "")
        where += [key for key, definition in catalog.items() if definition["table"] == table]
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
    connection: asyncpg.Connection, root: Path, module: str, catalog: EntityCatalog
) -> list[str]:
    """The columns a module's patches declare that its migrations have not added."""
    columns = _patch_columns(root, module, catalog)
    found = {schema: await read_schema(connection, schema) for schema, _, _ in columns}
    return [
        f"{schema}.{table}.{column}"
        for schema, table, column in sorted(columns)
        if ("column", table, column) not in found[schema].items
    ]


async def schema_drift(
    database_url: str,
    root: Path,
    manifests: Mapping[str, ModuleManifest],
    order: Sequence[str],
    *,
    hand_written: frozenset[str],
) -> dict[str, ModuleDrift]:
    """Apply every module of ``order`` and report each one's drift.

    ``order`` is in dependency order and complete. The whole database is read
    after each module. Its own schema must then match its metadata, and
    nothing else may have changed but the columns its patches declare. So
    every schema still matches once all modules are applied, and a later
    module that touches an earlier one is itself named.
    """
    catalog = load_entity_catalog(root, sorted(manifests))
    for name in order:
        check_module_links(manifests[name], catalog)
    drift: dict[str, ModuleDrift] = {}
    async with migrated_scratch(database_url, root) as (_, connection):
        before = await read_all_schemas(connection)
        for name in order:
            columns = _patch_columns(root, name, catalog)
            await apply_module(connection, name, root)
            after = await read_all_schemas(connection)
            own: list[str] | None = None
            if name not in hand_written:
                expected = await expected_schema(connection, manifests[name], catalog)
                own = diff_snapshots(after.get(name, SchemaSnapshot()), expected)
            drift[name] = ModuleDrift(
                own,
                _outside_changes(name, before, after, columns),
                await missing_patch_columns(connection, root, name, catalog),
            )
            before = after
    return drift


def _patch_columns(root: Path, module: str, catalog: EntityCatalog) -> set[tuple[str, str, str]]:
    """``(schema, table, column)`` of every column the module's patches declare elsewhere."""
    columns: set[tuple[str, str, str]] = set()
    for path in sorted((root / "modules" / module / "metadata" / "patches").glob("*.yaml")):
        file = path.relative_to(root)
        patch = _read_patch(path, file)
        for item in patch.get("add_fields") or []:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise SchemaError(f"{file}: every entry of 'add_fields' needs a 'name'")
            if not is_stored(item):
                continue
            target = catalog.get(str(patch.get("target")))
            if target is None:
                raise SchemaError(f"{file}: unknown target entity {patch.get('target')!r}")
            schema, _, table = str(target["table"]).partition(".")
            columns.add((schema, table, str(item["name"])))
    return columns


def _read_patch(path: Path, file: Path) -> dict[str, Any]:
    try:
        patch = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise SchemaError(f"{file}: invalid YAML ({exc})") from exc
    if not isinstance(patch, dict) or not isinstance(patch.get("add_fields") or [], list):
        raise SchemaError(f"{file}: a patch is a mapping, and its 'add_fields' a list")
    return patch


def _outside_changes(
    module: str,
    before: Mapping[str, SchemaSnapshot],
    after: Mapping[str, SchemaSnapshot],
    patch_columns: set[tuple[str, str, str]],
) -> list[str]:
    """What a module's migrations did outside its schema, beyond its patch columns."""
    lines: list[str] = []
    for schema in sorted((set(before) | set(after)) - {module}):
        if schema not in before:
            lines.append(f"- schema {schema}")
        if schema not in after:
            lines.append(f"+ schema {schema}")
        patched = {(table, column) for owner, table, column in patch_columns if owner == schema}
        now = after.get(schema, SchemaSnapshot())
        then = before.get(schema, SchemaSnapshot())
        kept = _without_additions(now, then, patched)
        for line in diff_snapshots(kept, then):
            sign, kind, rest = line.split(" ", 2)
            lines.append(f"{sign} {kind} {schema}.{rest}")
    return lines


def _without_additions(
    now: SchemaSnapshot, then: SchemaSnapshot, columns: set[tuple[str, str]]
) -> SchemaSnapshot:
    """``now`` without the added ``(table, column)`` pairs and the new rules built on them.

    What ``then`` already had stays: a patch may index its own column, not
    change the owner's index.
    """

    def is_addition(key: tuple[str, str, str], definition: str) -> bool:
        kind, table, name = key
        return key not in then.items and any(
            table == patched
            and (
                name == column
                if kind == "column"
                else re.search(rf"\b{re.escape(column)}\b", definition) is not None
            )
            for patched, column in columns
        )

    return SchemaSnapshot(
        {key: text for key, text in now.items.items() if not is_addition(key, text)}
    )
