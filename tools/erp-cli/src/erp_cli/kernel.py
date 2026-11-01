"""Kernel sync: the kernel's own metadata (``ARCHITECTURE.md`` §9.11).

``erp kernel sync`` upserts the kernel's entities (Company, Comment,
UserViewSettings, ...) from ``erp_core.kernel.metadata`` into ``meta.*``
without touching ``meta.installed_module``. Idempotent: a repeat run with
no YAML change applies nothing.
"""

from __future__ import annotations

import asyncio

import typer

from erp_cli.common import repo_root

kernel_app = typer.Typer(
    name="kernel",
    help="Sync the kernel's own metadata (entities, permissions).",
)


@kernel_app.command("sync")
def sync(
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
        help="Repo root holding schemas/ (default: this checkout).",
    ),
) -> None:
    """Sync kernel metadata into meta.* (idempotent, never touches installed_module)."""
    from erp_core.kernel.sync import sync_kernel_metadata
    from erp_core.metadata.sync import MetadataError

    from erp_cli.common import resolve_database_url

    url = resolve_database_url(database_url)
    root = repo_root() if not repo_root_opt else __import__("pathlib").Path(repo_root_opt)
    try:
        result = asyncio.run(sync_kernel_metadata(database_url=url, repo_root=root))
    except MetadataError as exc:
        raise typer.BadParameter(f"kernel sync failed: {exc}") from exc
    if result.changed:
        typer.echo(
            f"kernel: synced"
            f" ({result.entities} entities, {result.fields} fields,"
            f" {result.views} views, version {result.version})"
        )
    else:
        typer.echo(f"kernel: already up to date (version {result.version})")
