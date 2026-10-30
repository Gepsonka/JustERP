"""Module installer: applies module migrations forward-only, then syncs YAML metadata."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import asyncpg
import typer
from erp_core.metadata.sync import MetadataError, SyncResult, sync_module_metadata

modules_app = typer.Typer(name="modules", help="Install/upgrade ERP modules.")

_VALID_MODULE = re.compile(r"^[a-z][a-z0-9_]*$")


def _repo_root() -> Path:
    # tools/erp-cli/src/erp_cli/modules.py -> repo root (4 levels up)
    return Path(__file__).resolve().parents[4]


@modules_app.command("install")
def install(
    name: str = typer.Argument(..., help="Module name, e.g. core"),
    database_url: str = typer.Option(
        lambda: os.environ.get("DATABASE_URL", ""),
        help="Postgres URL (defaults to $DATABASE_URL)",
    ),
) -> None:
    """Apply pending migrations for a module, then sync its YAML metadata (both idempotent)."""
    if not database_url:
        raise typer.BadParameter("set DATABASE_URL or pass --database-url")
    if not _VALID_MODULE.match(name):
        raise typer.BadParameter(f"invalid module name: {name!r}")
    migrations_dir = _repo_root() / "modules" / name / "migrations"
    if not migrations_dir.is_dir():
        raise typer.BadParameter(f"no migrations dir: {migrations_dir}")
    files = sorted(migrations_dir.glob("*.sql"))
    if not files:
        typer.echo(f"nothing to install for module {name}")
        return
    try:
        result = asyncio.run(_install(name, database_url, files, _repo_root()))
    except MetadataError as exc:
        raise typer.BadParameter(f"metadata sync failed: {exc}") from exc
    typer.echo(f"module {name}: {len(files)} migration file(s) considered")
    if result.changed:
        typer.echo(
            f"module {name}: metadata synced"
            f" ({result.entities} entities, {result.fields} fields,"
            f" {result.views} views, version {result.version})"
        )
    else:
        typer.echo(f"module {name}: metadata already up to date (version {result.version})")


async def _install(name: str, database_url: str, files: list[Path], repo_root: Path) -> SyncResult:
    conn = await asyncpg.connect(database_url)
    try:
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
        applied = {
            r["filename"]
            for r in await conn.fetch(
                "select filename from meta.module_migrations where module = $1", name
            )
        }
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
        return await sync_module_metadata(name, conn=conn, repo_root=repo_root)
    finally:
        await conn.close()
