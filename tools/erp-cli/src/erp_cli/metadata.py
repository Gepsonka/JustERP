"""Metadata compiler check: compile every installed entity for every tenant (ARCH §7.5).

``erp metadata compile --check`` compiles each active entity of every
installed module for every tenant with the metadata compiler and reports
failures (patch errors, orphaned customizations). It exits non-zero on any
failure, so CI can gate on it. Without ``--check`` it prints the same
per-entity verdicts and still exits non-zero on failure. Layer failures
carry the entity key and layer (``[entity][layer] detail``) so the broken
layer is visible without re-running the compiler by hand.
"""

from __future__ import annotations

import asyncio
import os
from uuid import UUID

import asyncpg
import typer
from erp_core import errors
from erp_core.db import EngineTransaction
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.metadata.patches import PatchError

from erp_cli.common import resolve_database_url

metadata_app = typer.Typer(
    name="metadata",
    help="Compile installed entities per tenant; report patch/customization failures.",
)


@metadata_app.command("compile")
def compile_metadata(
    check: bool = typer.Option(
        False, "--check", help="CI mode: only failures and the summary are printed"
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
    engine_database_url: str = typer.Option(
        "",
        "--engine-database-url",
        envvar="ENGINE_DATABASE_URL",
        help="Engine-role URL used to read tenant customizations",
    ),
) -> None:
    """Compile every installed entity for every tenant; exit non-zero on failure."""
    url = resolve_database_url(database_url)
    engine_url = engine_database_url or os.environ.get("ENGINE_DATABASE_URL", "")
    if not engine_url:
        raise typer.BadParameter("set ENGINE_DATABASE_URL or pass --engine-database-url")
    failures = asyncio.run(_compile_all(url, engine_url))
    for tenant_slug, entity_key, message in failures:
        typer.echo(f"FAIL {tenant_slug}: {entity_key}: {message}")
    if failures:
        raise typer.Exit(code=1)
    if not check:
        typer.echo("metadata compiles clean")


async def _compile_all(url: str, engine_url: str) -> list[tuple[str, str, str]]:
    """Return (tenant slug, entity key, error) for every compile failure."""
    owner = await asyncpg.connect(url)
    try:
        tenants = await owner.fetch("select id, slug from core.tenant order by slug")
        entities = await owner.fetch(
            "select e.key from meta.entity e"
            " join meta.installed_module i on i.name = e.module"
            " where e.is_active and i.state = 'installed' order by e.key"
        )
        custom_targets = await owner.fetch(
            "select distinct tenant_id, target from meta.customization"
        )
    finally:
        await owner.close()
    extra: dict[str, set[str]] = {}
    for record in custom_targets:
        extra.setdefault(str(record["tenant_id"]), set()).add(str(record["target"]))
    failures: list[tuple[str, str, str]] = []
    for tenant in tenants:
        keys = {str(r["key"]) for r in entities} | extra.get(str(tenant["id"]), set())
        tenant_failures = await _compile_tenant(engine_url, tenant, sorted(keys))
        failures.extend(tenant_failures)
    return failures


async def _compile_tenant(
    engine_url: str, tenant: asyncpg.Record, keys: list[str]
) -> list[tuple[str, str, str]]:
    failures: list[tuple[str, str, str]] = []
    conn = await asyncpg.connect(engine_url)
    try:
        async with conn.transaction():
            await conn.execute("select set_config('app.tenant_id', $1, true)", str(tenant["id"]))
            tx = EngineTransaction(conn)
            tenant_id = UUID(str(tenant["id"]))
            for key in keys:
                try:
                    await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=key)
                except (errors.NotFound, errors.ValidationError, PatchError) as exc:
                    failures.append((str(tenant["slug"]), key, str(exc)))
    finally:
        await conn.close()
    return failures
