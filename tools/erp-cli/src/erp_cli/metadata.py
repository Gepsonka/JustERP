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
from uuid import UUID

import asyncpg
import typer
from erp_core import errors
from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.names import is_custom
from erp_core.db import CheckedConnection, EngineTransaction, resolve_database_url
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.metadata.patches import PatchError
from erp_core.metadata.workflows import step_label

from erp_cli.workflow_states import workflow_states

metadata_app = typer.Typer(
    name="metadata",
    help="Compile installed entities per tenant; report patch/customization failures.",
)
metadata_app.command("workflow-states")(workflow_states)


@metadata_app.command("compile")
def compile_metadata(
    check: bool = typer.Option(
        False, "--check", help="CI mode: only failures and the summary are printed"
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Compile every installed entity for every tenant; exit non-zero on failure.

    Orphaned customizations (targets an upgrade removed) are warnings, not
    failures: they are skipped by the compiler and listed here so an admin
    can fix or delete them (see ``erp metadata orphans``). An invalid tenant
    workflow is a failure: its documents cannot move until it is fixed.
    """
    url = resolve_database_url(database_url)
    failures, warnings, offers = asyncio.run(_compile_all(url, url))
    for tenant_slug, entity_key, message in failures:
        typer.echo(f"FAIL {tenant_slug}: {entity_key}: {message}")
    for tenant_slug, target, kind, reason in warnings:
        typer.echo(f"WARN {tenant_slug}: orphaned {kind} on {target}: {reason}")
    for tenant_slug, entity_key, steps in offers:
        typer.echo(f"NOTE {tenant_slug}: {entity_key}: the module's workflow also offers {steps}")
    if failures:
        raise typer.Exit(code=1)
    if not check:
        if warnings:
            typer.echo(f"metadata compiles with {len(warnings)} orphaned customization(s)")
        else:
            typer.echo("metadata compiles clean")


@metadata_app.command("orphans")
def list_orphans(
    tenant: str = typer.Option(
        "", "--tenant", help="Only list orphans for the tenant with this slug"
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """List orphaned tenant customizations (targets an upgrade removed)."""
    url = resolve_database_url(database_url)
    rows = asyncio.run(_fetch_orphans(url, tenant or None))
    if not rows:
        typer.echo("no orphaned customizations")
        return
    for slug, target, kind, reason in rows:
        typer.echo(f"{slug}: orphaned {kind} on {target}: {reason or 'target no longer exists'}")


def _longest_prefix(target: str, entity_keys: set[str]) -> str | None:
    """Entity key owning a customization target (view keys extend it)."""
    candidates = [key for key in entity_keys if target == key or target.startswith(key + ".")]
    return max(candidates, key=len) if candidates else None


async def _fetch_orphans(
    url: str, tenant_slug: str | None
) -> list[tuple[str, str, str, str | None]]:
    """Return (tenant slug, target, kind, reason) for flagged orphans."""
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        if tenant_slug:
            records = await conn.fetch(
                "select t.slug, c.target, c.kind, c.orphan_reason"
                " from meta.customization c join core.tenant t on t.id = c.tenant_id"
                " where c.is_orphaned and t.slug = $1 order by c.target, c.kind",
                tenant_slug,
            )
        else:
            records = await conn.fetch(
                "select t.slug, c.target, c.kind, c.orphan_reason"
                " from meta.customization c join core.tenant t on t.id = c.tenant_id"
                " where c.is_orphaned order by t.slug, c.target, c.kind"
            )
    finally:
        await conn.close()
    return [(str(r["slug"]), str(r["target"]), str(r["kind"]), r["orphan_reason"]) for r in records]


async def _compile_all(
    url: str, engine_url: str
) -> tuple[
    list[tuple[str, str, str]],
    list[tuple[str, str, str, str | None]],
    list[tuple[str, str, str]],
]:
    """Return failures (tenant slug, entity key, error), orphan warnings and offered steps."""
    owner = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        tenants = await owner.fetch("select id, slug from core.tenant order by slug")
        entities = await owner.fetch(
            "select e.key from meta.entity e"
            " left join meta.installed_module i on i.name = e.module"
            " where e.is_active and (e.module = 'core' or i.state = 'installed')"
            " order by e.key"
        )
        custom_targets = await owner.fetch(
            "select distinct tenant_id, target from meta.customization"
        )
        orphans = await owner.fetch(
            "select c.tenant_id, t.slug, c.target, c.kind, c.orphan_reason"
            " from meta.customization c join core.tenant t on t.id = c.tenant_id"
            " where c.is_orphaned order by t.slug, c.target, c.kind"
        )
    finally:
        await owner.close()
    entity_keys = {str(r["key"]) for r in entities}
    flagged = {(str(r["tenant_id"]), str(r["target"])) for r in orphans}
    extra: dict[str, set[str]] = {}
    for record in custom_targets:
        tenant_id, target = str(record["tenant_id"]), str(record["target"])
        if is_custom(target):
            continue  # compiled below with the entities the tenant made
        if target in entity_keys:
            extra.setdefault(tenant_id, set()).add(target)
        elif (tenant_id, target) in flagged:
            continue  # reported as an orphan warning below, not compiled
        else:
            # A live view-key target (or a garbage one): resolve to its
            # entity so patch errors surface, or fail loudly when unknown.
            entity = _longest_prefix(target, entity_keys)
            extra.setdefault(tenant_id, set()).add(entity or target)
    failures: list[tuple[str, str, str]] = []
    offers: list[tuple[str, str, str]] = []
    for tenant in tenants:
        keys = {str(r["key"]) for r in entities} | extra.get(str(tenant["id"]), set())
        tenant_failures, tenant_offers = await _compile_tenant(engine_url, tenant, sorted(keys))
        failures.extend(tenant_failures)
        offers.extend(tenant_offers)
    warnings = [
        (str(r["slug"]), str(r["target"]), str(r["kind"]), r["orphan_reason"]) for r in orphans
    ]
    return failures, warnings, offers


async def _compile_tenant(
    engine_url: str, tenant: asyncpg.Record, keys: list[str]
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    failures: list[tuple[str, str, str]] = []
    offers: list[tuple[str, str, str]] = []
    conn = await asyncpg.connect(engine_url, connection_class=CheckedConnection)
    try:
        async with conn.transaction():
            tenant_id = UUID(str(tenant["id"]))
            tx = EngineTransaction(conn, tenant_id=tenant_id)
            made = await applied_entities(conn, tenant_id=tenant_id)
            for key in (*keys, *sorted(made)):
                try:
                    entity, _ = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=key)
                except (errors.NotFound, errors.ValidationError, PatchError) as exc:
                    failures.append((str(tenant["slug"]), key, str(exc)))
                    continue
                if entity.workflow_problem is not None:
                    failures.append(
                        (str(tenant["slug"]), key, f"approvals blocked: {entity.workflow_problem}")
                    )
                elif entity.workflow_offers:
                    steps = ", ".join(step_label(step) for step in entity.workflow_offers)
                    offers.append((str(tenant["slug"]), key, steps))
    finally:
        await conn.close()
    return failures, offers
