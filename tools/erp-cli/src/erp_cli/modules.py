"""Module catalog commands: list, install and upgrade (ARCHITECTURE.md §9.5, §9.7).

Install and upgrade share one forward-only engine: for each module in
dependency order, apply pending ``modules/<name>/migrations/*.sql`` files
via :func:`erp_core.modules.migrations.apply_module_migrations` (tracked
in ``meta.module_migrations`` with SHA-256 checksums) and sync the module
YAML into ``meta.*`` via :func:`erp_core.metadata.sync.sync_module_metadata`.
Both are idempotent: a repeat run with no new migrations and no YAML
change is a silent no-op that reports the current version.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import asyncpg
import typer
from erp_core.metadata.sync import MetadataError, SyncResult, sync_module_metadata
from erp_core.modules.migrations import (
    MigrationChecksumError,
    apply_module_migrations,
    verify_module_migrations,
)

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


async def _ensure_many(
    names: list[str], database_url: str, root: Path
) -> tuple[dict[str, tuple[int, int, SyncResult]], list[str]]:
    """Apply pending migrations and sync metadata for ``names`` in order."""
    conn = await asyncpg.connect(database_url)
    try:
        outcomes: dict[str, tuple[int, int, SyncResult]] = {}
        warnings: list[str] = []
        targets = [(name, root / "modules" / name / "migrations") for name in names]
        # Fail fast: verify every targeted module before applying anything,
        # so a tampered file later in dependency order blocks earlier
        # modules' new migrations too (§9.5).
        await verify_module_migrations(conn, targets)
        for name in names:
            # Thin caller: the checksummed runner in erp-core owns the
            # ledger, the tamper check, and the installer lock (§9.5).
            # Filename order inside the module comes from the runner;
            # module order comes from ``ordered_for`` above.
            applied = await apply_module_migrations(
                conn, name, root / "modules" / name / "migrations"
            )
            warnings.extend(applied.warnings)
            try:
                result = await sync_module_metadata(name, conn=conn, repo_root=root)
            except MetadataError as exc:
                raise MetadataError(f"module {name}: {exc}") from exc
            outcomes[name] = (len(applied.applied), applied.total_files, result)
        # Orphan detection (§8): an upgrade may have removed targets that
        # tenant customizations point at. Flag them (and revive restored
        # ones) now, so the next compile skips them with a warning instead
        # of crashing or silently applying them elsewhere.
        try:
            from erp_core.metadata.customizations import refresh_orphan_flags

            orphan_report = await refresh_orphan_flags(conn)
        except asyncpg.UndefinedColumnError:
            orphan_report = {"orphaned": [], "revived": []}
        for row in orphan_report["orphaned"]:
            warnings.append(
                f"orphaned customization {row['tenant_id'][:8]}: "
                f"{row['kind']} on {row['target']}: {row['reason']}"
            )
        for row in orphan_report["revived"]:
            warnings.append(
                f"revived customization {row['tenant_id'][:8]}: "
                f"{row['kind']} on {row['target']} applies again"
            )
        return outcomes, warnings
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


def _repo_root(repo_root_opt: str) -> Path:
    """Resolve the repo root holding ``modules/`` (issue #42).

    ``--repo-root`` (or ``$JUSTERP_REPO_ROOT``) lets the previous-release
    upgrade flow install the exported release's modules from a directory
    outside this checkout; empty means the checked-out repo.
    """
    if repo_root_opt:
        root = Path(repo_root_opt).expanduser().resolve()
        if not (root / "modules").is_dir():
            raise typer.BadParameter(f"no modules/ under --repo-root {root}")
        return root
    return repo_root()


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
        outcomes, warnings = asyncio.run(_ensure_many(ordered, database_url, root))
    except MigrationChecksumError as exc:
        # Tampered migration: non-zero exit naming module, file, both hashes.
        raise typer.BadParameter(str(exc)) from exc
    except MetadataError as exc:
        raise typer.BadParameter(f"metadata sync failed: {exc}") from exc
    for warning in warnings:
        typer.echo(f"warning: {warning}")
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
    repo_root_opt: str = typer.Option(
        "",
        "--repo-root",
        envvar="JUSTERP_REPO_ROOT",
        help="Repo root holding modules/ (default: this checkout).",
    ),
) -> None:
    """Apply pending migrations for a module, then sync its YAML metadata (idempotent)."""
    url = resolve_database_url(database_url)
    root = _repo_root(repo_root_opt)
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
    repo_root_opt: str = typer.Option(
        "",
        "--repo-root",
        envvar="JUSTERP_REPO_ROOT",
        help="Repo root holding modules/ (default: this checkout).",
    ),
) -> None:
    """Apply new migrations and re-sync metadata (no-op when nothing changed)."""
    url = resolve_database_url(database_url)
    root = _repo_root(repo_root_opt)
    ordered, _ = _targets(name, all_modules, root)
    _run_ensure("upgraded", ordered, url, root)
