"""Module catalog commands: list, install and upgrade (ARCHITECTURE.md §9.5, §9.7).

Install and upgrade share one forward-only engine: for each module in
dependency order, apply pending ``modules/<name>/migrations/*.sql`` files
(tracked in ``meta.module_migrations``) and sync the module YAML into
``meta.*`` via :func:`erp_core.metadata.sync.sync_module_metadata`. Both
are idempotent: a repeat run with no new migrations and no YAML change is
a silent no-op that reports the current version.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import asyncpg
import typer
from erp_core.metadata.sync import MetadataError, SyncResult, sync_module_metadata

from erp_cli.common import (
    manifests_or_error,
    ordered_for,
    repo_root,
    resolve_database_url,
    validate_module_name,
)

modules_app = typer.Typer(
    name="modules",
    help="List, install and upgrade ERP modules (migrate + sync metadata).",
)


async def _fetch_installed(
    conn: asyncpg.Connection,
) -> tuple[dict[str, tuple[str, str]], dict[str, int]]:
    """Installed state and per-module enabled-tenant counts (missing tables -> empty)."""
    try:
        rows = await conn.fetch("select name, version, state from meta.installed_module")
    except asyncpg.UndefinedTableError:
        return {}, {}
    installed = {r["name"]: (str(r["version"]), str(r["state"])) for r in rows}
    try:
        counts = await conn.fetch(
            "select module, count(*)::int as tenants from meta.tenant_module"
            " where state = 'enabled' group by module"
        )
    except asyncpg.UndefinedTableError:
        return installed, {}
    return installed, {r["module"]: int(r["tenants"]) for r in counts}


async def _apply_pending(conn: asyncpg.Connection, name: str, files: list[Path]) -> int:
    await conn.execute(
        """
        create table if not exists meta.module_migrations (
          module text not null,
          filename text not null,
          applied_at timestamptz not null default now(),
          primary key (module, filename)
        )
        """
    )
    # Catalog posture for the ledger (supabase/migrations/0011_*): forced
    # RLS with an engine-only policy and no client grants. Idempotent, so a
    # repeat install stays a no-op and heals pre-0011 databases.
    await conn.execute("alter table meta.module_migrations enable row level security")
    await conn.execute("alter table meta.module_migrations force row level security")
    await conn.execute("drop policy if exists engine_all on meta.module_migrations")
    await conn.execute(
        "create policy engine_all on meta.module_migrations"
        " for all to erp_engine using (true) with check (true)"
    )
    await conn.execute(
        "grant select, insert, update, delete on meta.module_migrations to erp_engine"
    )
    await conn.execute("revoke all on meta.module_migrations from public, anon, authenticated")
    applied = {
        r["filename"]
        for r in await conn.fetch(
            "select filename from meta.module_migrations where module = $1", name
        )
    }
    count = 0
    for path in files:
        if path.name in applied:
            continue
        async with conn.transaction():
            await conn.execute(path.read_text())
            await conn.execute(
                "insert into meta.module_migrations (module, filename) values ($1, $2)",
                name,
                path.name,
            )
        count += 1
    return count


async def _ensure_many(
    names: list[str], database_url: str, root: Path
) -> dict[str, tuple[int, int, SyncResult]]:
    """Apply pending migrations and sync metadata for ``names`` in order."""
    conn = await asyncpg.connect(database_url)
    try:
        outcomes: dict[str, tuple[int, int, SyncResult]] = {}
        for name in names:
            migrations_dir = root / "modules" / name / "migrations"
            files = sorted(migrations_dir.glob("*.sql")) if migrations_dir.is_dir() else []
            applied = await _apply_pending(conn, name, files)
            try:
                result = await sync_module_metadata(name, conn=conn, repo_root=root)
            except MetadataError as exc:
                raise MetadataError(f"module {name}: {exc}") from exc
            outcomes[name] = (applied, len(files), result)
        return outcomes
    finally:
        await conn.close()


def _echo_outcome(verb: str, name: str, applied: int, total: int, result: SyncResult) -> None:
    if applied or result.changed:
        typer.echo(
            f"module {name}: {verb}"
            f" ({applied} migration(s) applied,"
            f" {result.entities} entities, {result.fields} fields,"
            f" {result.views} views, version {result.version})"
        )
    else:
        typer.echo(
            f"module {name}: already up to date"
            f" ({total} migration file(s), version {result.version})"
        )


def _targets(name: str | None, all_modules: bool, root: Path) -> tuple[list[str], Path]:
    manifests = manifests_or_error(root)
    if all_modules and name:
        raise typer.BadParameter("pass either MODULE or --all, not both")
    if all_modules:
        wanted = sorted(manifests)
    elif name:
        validate_module_name(name)
        if name not in manifests:
            raise typer.BadParameter(f"unknown module: {name!r}")
        wanted = [name]
    else:
        raise typer.BadParameter("pass a MODULE name or --all")
    ordered = ordered_for(wanted, manifests)
    for target in wanted:
        if not (root / "modules" / target / "migrations").is_dir():
            raise typer.BadParameter(f"no migrations dir for module: {target!r}")
    return ordered, root


def _run_ensure(verb: str, ordered: list[str], database_url: str, root: Path) -> None:
    try:
        outcomes = asyncio.run(_ensure_many(ordered, database_url, root))
    except MetadataError as exc:
        raise typer.BadParameter(f"metadata sync failed: {exc}") from exc
    for mod in ordered:
        applied, total, result = outcomes[mod]
        _echo_outcome(verb, mod, applied, total, result)


@modules_app.command("list")
def list_modules(
    database_url: str = typer.Option(
        "",
        "--database-url",
        envvar="DATABASE_URL",
        help="Postgres URL (defaults to $DATABASE_URL; list works without it)",
    ),
) -> None:
    """List available modules with version, installed state and enabled tenants."""
    root = repo_root()
    manifests = manifests_or_error(root)
    installed: dict[str, tuple[str, str]] = {}
    counts: dict[str, int] = {}
    url = database_url or os.environ.get("DATABASE_URL", "")
    if url:
        try:
            installed, counts = asyncio.run(_fetch_lists(url))
        except (OSError, asyncpg.PostgresError) as exc:
            typer.echo(f"warning: cannot reach database ({exc}); showing manifests only")
    typer.echo("name\tversion\tinstalled\ttenants")
    for name in sorted(manifests):
        version = str(manifests[name].version)
        state = installed.get(name, ("-", "available"))[1]
        tenants = str(counts.get(name, 0)) if url and (installed or counts) else "-"
        typer.echo(f"{name}\t{version}\t{state}\t{tenants}")


async def _fetch_lists(
    database_url: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, int]]:
    conn = await asyncpg.connect(database_url)
    try:
        return await _fetch_installed(conn)
    finally:
        await conn.close()


@modules_app.command("install")
def install(
    name: str | None = typer.Argument(None, help="Module name, e.g. core"),
    all_modules: bool = typer.Option(
        False, "--all", help="Install every available module in dependency order"
    ),
    database_url: str = typer.Option(
        "",
        "--database-url",
        envvar="DATABASE_URL",
        help="Postgres URL (defaults to $DATABASE_URL)",
    ),
) -> None:
    """Apply pending migrations for a module, then sync its YAML metadata (idempotent)."""
    url = resolve_database_url(database_url)
    root = repo_root()
    ordered, _ = _targets(name, all_modules, root)
    _run_ensure("installed", ordered, url, root)


@modules_app.command("upgrade")
def upgrade(
    name: str | None = typer.Argument(None, help="Module name, e.g. crm"),
    all_modules: bool = typer.Option(
        False, "--all", help="Upgrade every available module in dependency order"
    ),
    database_url: str = typer.Option(
        "",
        "--database-url",
        envvar="DATABASE_URL",
        help="Postgres URL (defaults to $DATABASE_URL)",
    ),
) -> None:
    """Apply new migrations and re-sync metadata (no-op when nothing changed)."""
    url = resolve_database_url(database_url)
    root = repo_root()
    ordered, _ = _targets(name, all_modules, root)
    _run_ensure("upgraded", ordered, url, root)
