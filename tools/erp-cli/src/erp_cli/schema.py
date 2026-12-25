"""``erp db revision`` and ``erp db check``: module migrations from metadata (ADR 0013).

Both build a scratch database next to the one ``DATABASE_URL`` names
(:mod:`erp_cli.drift`) and compare what the committed migrations leave there
with the tables compiled from the entity YAML (:mod:`erp_core.schema`).

- ``erp db revision <module>`` writes the difference as the module's next
  migration file, for review.
- ``erp db check`` fails when there is a difference: the metadata changed
  without a migration, or the other way round. CI runs it.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Coroutine, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import asyncpg
import typer
from erp_core.db import resolve_database_url
from erp_core.metadata.sync import MetadataError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.migrations import migration_files
from erp_core.schema import (
    SchemaError,
    compile_module_schema,
    diff_snapshots,
    load_entity_catalog,
    quote_identifier,
    read_schema,
)

from erp_cli.common import manifests_or_error, ordered_for, repo_root
from erp_cli.db import PlatformMigrationError
from erp_cli.drift import (
    MigrationError,
    ModuleDrift,
    apply_module,
    expected_schema,
    migrated_scratch,
    run_with_cleanup,
    schema_drift,
)

__all__ = ["HAND_WRITTEN_MODULES", "check", "revision"]

#: Modules whose migrations are still hand-written SQL over
#: ``core.create_entity_table``: their schema is not compared, only their
#: links, and what they change outside their own schema, are checked. Part 2
#: of issue #365 converts them and removes this set. Until then only a new
#: module with a ``ledger`` entity may join it: ledger tables are not
#: generated yet.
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

#: The shell's exit code for a process ended by SIGTERM.
_TERMINATED: Final = 143

_MIGRATION_NUMBER: Final = re.compile(r"^(\d{4,})_")
_SLUG: Final = re.compile(r"^[a-z][a-z0-9_]*$")

_REVIEW: Final = "-- REVIEW"

_HEADER: Final = """\
-- {title}
--
-- Generated from modules/{module}/metadata by `erp db revision {module}`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.
"""


def _next_number(files: Iterable[Path]) -> int:
    numbers = [int(match[1]) for file in files if (match := _MIGRATION_NUMBER.match(file.name))]
    return max(numbers, default=0) + 1


def _migration_text(
    module: str, slug: str, statements: Sequence[str], review: Sequence[str]
) -> str:
    title = f"{module}: {slug.replace('_', ' ')}"
    lines = [_HEADER.format(title=title, module=module)]
    if review:
        lines.append(f"{_REVIEW}, then remove these lines. This migration:")
        lines += [f"-- * {note}." for note in review]
        lines.append("")
    lines += ["SET LOCAL lock_timeout = '5s';", ""]
    lines += [f"{statement}\n" for statement in statements]
    return "\n".join(lines).rstrip("\n") + "\n"


def _unreviewed(root: Path, modules: Iterable[str]) -> list[Path]:
    """Migrations that still carry the generator's ``REVIEW`` comment."""
    return [
        file
        for module in modules
        for file in migration_files(root / "modules" / module / "migrations")
        if any(line.startswith(_REVIEW) for line in file.read_text(encoding="utf-8").splitlines())
    ]


async def _write_revision(
    database_url: str,
    root: Path,
    manifests: Mapping[str, ModuleManifest],
    module: str,
    slug: str,
) -> tuple[Path | None, list[str]]:
    """Generate the next migration; returns its path and what it leaves different.

    No path: nothing to generate, though differences may remain that only a
    person can remove.
    """
    from erp_cli.autogenerate import generate_migration

    catalog = load_entity_catalog(root, sorted(manifests))
    directory = root / "modules" / module / "migrations"
    files = migration_files(directory)
    metadata = compile_module_schema(manifests[module], catalog)
    async with migrated_scratch(database_url, root) as (scratch_url, connection):
        for name in ordered_for([module], dict(manifests)):
            await apply_module(connection, name, root)
        actual = await read_schema(connection, module)
        expected = await expected_schema(connection, manifests[module], catalog)
        difference = diff_snapshots(actual, expected)
        if files and not difference:
            return None, []
        generated = await generate_migration(
            scratch_url, metadata, actual=actual, expected=expected
        )
        statements = list(generated.statements)
        if not files:
            statements.insert(0, f"CREATE SCHEMA IF NOT EXISTS {quote_identifier(module)};")
        if not statements:
            return None, difference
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


def _fail(message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(1)


def _run[T](work: Coroutine[Any, Any, T]) -> T:
    """Run a command's database work; report its failures and exit."""
    try:
        return run_with_cleanup(work)
    except (SchemaError, MetadataError, PlatformMigrationError, MigrationError) as exc:
        raise _fail(str(exc)) from exc
    except (OSError, asyncpg.PostgresError) as exc:
        raise _fail(f"cannot build the scratch database: {exc}") from exc
    except asyncio.CancelledError:
        raise typer.Exit(_TERMINATED) from None


def _echo_lines(lines: Iterable[str]) -> None:
    for line in lines:
        typer.echo(f"  {line}", err=True)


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
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(_migration_text(module, slug, [], []), encoding="utf-8")
        typer.echo(f"wrote {path.relative_to(root)} (empty)")
        return
    written, remaining = _run(
        _write_revision(resolve_database_url(database_url), root, manifests, module, slug)
    )
    if written is not None:
        typer.echo(f"wrote {written.relative_to(root)}: review it, then commit it")
        if remaining:
            typer.echo("finish it by hand; still different ('-' database, '+' metadata):", err=True)
    elif remaining:
        typer.echo(
            f"wrote nothing: module {module} differs only in what is never generated. Take it"
            " out of the migrations, or drop it in one written by hand (--empty):",
            err=True,
        )
    else:
        typer.echo(f"module {module}: the migrations already match the metadata")
    if remaining:
        _echo_lines(remaining)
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
    drift = _run(
        schema_drift(
            resolve_database_url(database_url),
            root,
            manifests,
            order,
            hand_written=HAND_WRITTEN_MODULES,
        )
    )
    unreviewed = _unreviewed(root, order)
    for file in unreviewed:
        typer.echo(
            f"{file.relative_to(root)}: do what its REVIEW comment says, then remove the comment",
            err=True,
        )
    drifted = [name for name in order if _report(name, drift[name])]
    if drifted or unreviewed:
        raise typer.Exit(1)
    compared = [name for name in order if drift[name].own is not None]
    skipped = [name for name in order if drift[name].own is None]
    typer.echo(f"migrations match the metadata: {', '.join(compared) or 'nothing compared'}")
    if skipped:
        typer.echo(f"hand-written, not compared (issue #365, part 2): {', '.join(skipped)}")


def _report(module: str, drift: ModuleDrift) -> bool:
    """Print what is wrong with one module; whether anything is."""
    if drift.own:
        typer.echo(f"module {module}: migrations ('-') and metadata ('+') disagree:", err=True)
        _echo_lines(drift.own)
        if all(line[2:].startswith("object ") for line in drift.own):
            advice = "take these out of the migrations: they are never generated"
        else:
            advice = f"run `erp db revision {module} -m <what_changed>`"
        typer.echo(f"  {advice}", err=True)
    if drift.outside:
        typer.echo(
            f"module {module}: its migrations change what belongs to others"
            " ('-' added, '+' missing):",
            err=True,
        )
        _echo_lines(drift.outside)
    return bool(drift.own or drift.outside)
