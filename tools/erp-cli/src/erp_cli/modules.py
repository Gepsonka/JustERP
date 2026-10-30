"""Module installer: applies modules/<name>/migrations/*.sql forward-only."""

from __future__ import annotations

import os
import re
from pathlib import Path

import asyncpg
import typer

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
    """Apply pending migrations for a module (idempotent, forward-only)."""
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
    import asyncio

    asyncio.run(_apply(name, database_url, files))
    typer.echo(f"module {name}: {len(files)} migration file(s) considered")


async def _apply(name: str, database_url: str, files: list[Path]) -> None:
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
    finally:
        await conn.close()
