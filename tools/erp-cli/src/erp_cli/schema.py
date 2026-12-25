"""``erp db revision`` and ``erp db check``: module migrations from metadata (ADR 0013).

Both build a scratch database next to the one ``DATABASE_URL`` names, apply
the platform migrations and then every needed module's committed migrations
to it, and compare the result with the tables compiled from the entity YAML
(:mod:`erp_core.schema`). The scratch database is dropped afterwards; the
database behind ``DATABASE_URL`` is never read or changed.

- ``erp db revision <module>`` writes the difference as the module's next
  migration file, for review.
- ``erp db check`` fails when there is a difference: the metadata changed
  without a migration, or the other way round. CI runs it.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

import asyncpg
import typer
import yaml
from erp_core.db import resolve_database_url
from erp_core.metadata.sync import MetadataError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.migrations import apply_module_migrations, migration_files
from erp_core.schema import (
    EntityCatalog,
    SchemaError,
    SchemaSnapshot,
    check_module_links,
    compile_module_schema,
    diff_snapshots,
    load_entity_catalog,
    quote_identifier,
    read_schema,
    schema_ddl,
)

from erp_cli.common import manifests_or_error, ordered_for, repo_root
from erp_cli.db import (
    PlatformMigrationError,
    _database_of,
    _with_database,
    apply_platform_migrations,
)

__all__ = ["HAND_WRITTEN_MODULES", "check", "revision", "schema_drift"]

#: Modules whose migrations are still hand-written SQL over
#: ``core.create_entity_table``: their schema is not compared, only their
#: links are checked. Part 2 of issue #365 converts them and removes this
#: set; a new module must never join it.
HAND_WRITTEN_MODULES: Final = frozenset(
    {
        "accounting",
        "compliance",
        "config_as_code",
        "import_export",
        "inventory",
        "masterdata",
        "notifications",
        "payments",
        "printing",
        "purchasing",
        "reporting",
        "sales",
        "tax_hu",
        "webhooks",
    }
)

_MIGRATION_NUMBER: Final = re.compile(r"^(\d{4,})_")
_SLUG: Final = re.compile(r"^[a-z][a-z0-9_]*$")

_HEADER: Final = """\
-- {title}
--
-- Generated from modules/{module}/metadata by `erp db revision {module}`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.
"""


@asynccontextmanager
async def _scratch_database(database_url: str) -> AsyncIterator[str]:
    """A throwaway database on the same server, holding the platform schema."""
    name = f"{_database_of(database_url)[:40]}_schema_{secrets.token_hex(4)}"
    maintenance = _with_database(database_url, "postgres")
    await _execute(maintenance, f'CREATE DATABASE "{name}"')
    try:
        yield _with_database(database_url, name)
    finally:
        await _execute(maintenance, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


async def _execute(database_url: str, statement: str) -> None:
    connection = await asyncpg.connect(database_url)
    try:
        await connection.execute(statement)
    finally:
        await connection.close()


@asynccontextmanager
async def _migrated_scratch(
    database_url: str, root: Path
) -> AsyncIterator[tuple[str, asyncpg.Connection]]:
    async with _scratch_database(database_url) as scratch_url:
        connection = await asyncpg.connect(scratch_url)
        try:
            await apply_platform_migrations(connection, root / "db" / "migrations")
            yield scratch_url, connection
        finally:
            await connection.close()


async def _expected_schema(
    connection: asyncpg.Connection, manifest: ModuleManifest, catalog: EntityCatalog
) -> SchemaSnapshot:
    """What the metadata compiles to, as this server prints it (built and rolled back)."""
    transaction = connection.transaction()
    await transaction.start()
    try:
        await connection.execute(f"DROP SCHEMA IF EXISTS {quote_identifier(manifest.name)} CASCADE")
        for statement in schema_ddl(compile_module_schema(manifest, catalog)):
            await connection.execute(statement)
        return await read_schema(connection, manifest.name)
    finally:
        await transaction.rollback()


async def schema_drift(
    database_url: str,
    root: Path,
    manifests: Mapping[str, ModuleManifest],
    order: Sequence[str],
    *,
    hand_written: frozenset[str] = HAND_WRITTEN_MODULES,
) -> dict[str, list[str]]:
    """Per compared module, how its migrated schema differs from its metadata.

    ``order`` is in dependency order and complete (:func:`ordered_for`).
    """
    catalog = load_entity_catalog(root, sorted(manifests))
    for name in order:
        check_module_links(manifests[name], catalog)
    drift: dict[str, list[str]] = {}
    async with _migrated_scratch(database_url, root) as (_, connection):
        for name in order:
            await apply_module_migrations(connection, name, root / "modules" / name / "migrations")
            if name not in hand_written:
                expected = await _expected_schema(connection, manifests[name], catalog)
                drift[name] = diff_snapshots(await read_schema(connection, name), expected)
    return drift


def _next_number(files: Iterable[Path]) -> int:
    numbers = [int(match[1]) for file in files if (match := _MIGRATION_NUMBER.match(file.name))]
    return max(numbers, default=0) + 1


def _migration_text(
    module: str, slug: str, statements: Sequence[str], review: Sequence[str]
) -> str:
    title = f"{module}: {slug.replace('_', ' ')}"
    lines = [_HEADER.format(title=title, module=module)]
    if review:
        lines.append("-- REVIEW, then remove these lines. This migration:")
        lines += [f"-- * {note}." for note in review]
        lines.append("")
    lines += ["SET LOCAL lock_timeout = '5s';", ""]
    lines += [f"{statement}\n" for statement in statements]
    return "\n".join(lines).rstrip("\n") + "\n"


async def _write_revision(
    database_url: str,
    root: Path,
    manifests: Mapping[str, ModuleManifest],
    module: str,
    slug: str,
) -> tuple[Path | None, list[str]]:
    """Generate the next migration; returns its path and what it leaves different."""
    from erp_cli.autogenerate import generate_migration

    catalog = load_entity_catalog(root, sorted(manifests))
    directory = root / "modules" / module / "migrations"
    files = migration_files(directory)
    metadata = compile_module_schema(manifests[module], catalog)
    async with _migrated_scratch(database_url, root) as (scratch_url, connection):
        for name in ordered_for([module], dict(manifests)):
            await apply_module_migrations(connection, name, root / "modules" / name / "migrations")
        actual = await read_schema(connection, module)
        expected = await _expected_schema(connection, manifests[module], catalog)
        if files and not diff_snapshots(actual, expected):
            return None, []
        generated = await generate_migration(
            scratch_url, metadata, actual=actual, expected=expected
        )
        statements = list(generated.statements)
        if not files:
            statements.insert(0, f"CREATE SCHEMA IF NOT EXISTS {quote_identifier(module)};")
        path = directory / f"{_next_number(files):04d}_{slug}.sql"
        text = _migration_text(module, slug, statements, generated.review)
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        try:
            async with connection.transaction():
                await connection.execute(text)
            return path, diff_snapshots(await read_schema(connection, module), expected)
        except asyncpg.PostgresError as exc:
            return path, [f"it does not apply to an empty database: {exc}"]


_DATABASE_URL_OPTION = typer.Option(
    "",
    "--database-url",
    envvar="DATABASE_URL",
    help="Postgres server to build the scratch database on (defaults to $DATABASE_URL).",
)
_REPO_ROOT_OPTION = typer.Option(
    "",
    "--repo-root",
    envvar="JUSTERP_REPO_ROOT",
    help="Repo root holding modules/ (default: this checkout).",
)


def _root(repo_root_opt: str) -> Path:
    return Path(repo_root_opt).expanduser().resolve() if repo_root_opt else repo_root()


def _warn_about_patch_fields(root: Path, module: str) -> None:
    """Columns on another module's table are the patching module's own hand-written step."""
    for path in sorted((root / "modules" / module / "metadata" / "patches").glob("*.yaml")):
        patch = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        fields = [field["name"] for field in patch.get("add_fields") or []]
        if fields:
            typer.echo(
                f"warning: {path.relative_to(root)} adds {', '.join(fields)} to"
                f" {patch.get('target')}: its columns are neither generated nor checked,"
                " write them by hand",
                err=True,
            )


def _fail(message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(1)


def revision(
    module: str = typer.Argument(..., help="Module name, e.g. crm"),
    message: str = typer.Option(
        "",
        "--message",
        "-m",
        help="What changes, as snake_case; it names the file (default for the first one: init).",
    ),
    empty: bool = typer.Option(
        False, "--empty", help="Write an empty file for a hand-written step (a data migration)."
    ),
    database_url: str = _DATABASE_URL_OPTION,
    repo_root_opt: str = _REPO_ROOT_OPTION,
) -> None:
    """Write a module's next migration from the changes in its entity metadata."""
    root = _root(repo_root_opt)
    manifests = manifests_or_error(root)
    if module not in manifests:
        raise typer.BadParameter(f"unknown module: {module!r}")
    if module in HAND_WRITTEN_MODULES:
        raise typer.BadParameter(
            f"module {module!r} still has hand-written migrations (issue #365, part 2)"
        )
    directory = root / "modules" / module / "migrations"
    files = migration_files(directory)
    slug = message or ("" if files else "init")
    if not _SLUG.match(slug):
        raise typer.BadParameter("pass -m with a snake_case description, e.g. -m add_tax_number")
    if empty:
        path = directory / f"{_next_number(files):04d}_{slug}.sql"
        path.write_text(_migration_text(module, slug, [], []), encoding="utf-8")
        typer.echo(f"wrote {path.relative_to(root)} (empty)")
        return
    _warn_about_patch_fields(root, module)
    try:
        written, remaining = asyncio.run(
            _write_revision(resolve_database_url(database_url), root, manifests, module, slug)
        )
    except (SchemaError, MetadataError, PlatformMigrationError) as exc:
        raise _fail(str(exc)) from exc
    except (OSError, asyncpg.PostgresError) as exc:
        raise _fail(f"cannot build the scratch database: {exc}") from exc
    if written is None:
        typer.echo(f"module {module}: the migrations already match the metadata")
        return
    typer.echo(f"wrote {written.relative_to(root)}: review it, then commit it")
    if remaining:
        typer.echo("finish it by hand; still different ('-' database, '+' metadata):", err=True)
        for line in remaining:
            typer.echo(f"  {line}", err=True)
        raise typer.Exit(1)


def check(
    module: str = typer.Argument("", help="Only this module and what it needs (default: all)."),
    database_url: str = _DATABASE_URL_OPTION,
    repo_root_opt: str = _REPO_ROOT_OPTION,
) -> None:
    """Fail when a module's migrations and its entity metadata disagree."""
    root = _root(repo_root_opt)
    manifests = manifests_or_error(root)
    if module and module not in manifests:
        raise typer.BadParameter(f"unknown module: {module!r}")
    order = ordered_for([module] if module else sorted(manifests), manifests)
    for name in order:
        _warn_about_patch_fields(root, name)
    try:
        drift = asyncio.run(
            schema_drift(resolve_database_url(database_url), root, manifests, order)
        )
    except (SchemaError, MetadataError, PlatformMigrationError) as exc:
        raise _fail(str(exc)) from exc
    except (OSError, asyncpg.PostgresError) as exc:
        raise _fail(f"cannot build the schema from the migrations: {exc}") from exc
    drifted = {name: lines for name, lines in drift.items() if lines}
    for name, lines in drifted.items():
        typer.echo(f"module {name}: migrations ('-') and metadata ('+') disagree:", err=True)
        for line in lines:
            typer.echo(f"  {line}", err=True)
        typer.echo(f"  run `erp db revision {name} -m <what_changed>`", err=True)
    if drifted:
        raise typer.Exit(1)
    skipped = [name for name in order if name not in drift]
    typer.echo(f"migrations match the metadata: {', '.join(drift) or 'nothing compared'}")
    if skipped:
        typer.echo(f"hand-written, not compared (issue #365, part 2): {', '.join(skipped)}")
