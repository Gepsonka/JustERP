"""Tenant configuration as code: export, diff, apply (issues #106, #224).

The platform operator path: move a tenant's configuration (customization
layers, roles and profiles, settings, webhooks without secrets, enabled
modules) between deployments as reviewable YAML. ``diff`` is the dry run
with a change plan and conflict detection; ``apply`` runs it
transactionally per kind.

Contributed by the optional ``config_as_code`` module through the
``erp.cli`` entry-point group: ``erp config ...`` only exists when the
module is in the build.

The commands run on the engine library (:mod:`erp_config_as_code.engine`)
with operator database connections. The issue asks the CLI to use the public
API instead, but API-client authentication does not exist yet (#104), so
the library is designed for an API-backed backend to replace the direct
one without changing the plan format — see ``ARCHITECTURE.md`` §12.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import UUID

import asyncpg
import typer
from erp_core.config_kinds import ConfigFileError
from erp_core.db import CheckedConnection, resolve_database_url
from erp_core.errors import DomainError
from erp_core.modules.registration import Module
from erp_core.sdk import build_engine_registries

from erp_config_as_code.engine import (
    apply_plan,
    export_tenant,
    plan_for_apply,
)
from erp_config_as_code.files import export_to_dir, load_from_dir
from erp_config_as_code.model import ApplyReport, ConfigPlan, TenantConfig

config_app = typer.Typer(
    name="config",
    help="Move tenant configuration between deployments as versioned YAML.",
)


async def _tenant_id(owner: asyncpg.Connection, slug: str) -> UUID:
    row = await owner.fetchrow("select id from core.tenant where slug = $1", slug)
    if row is None:
        raise typer.BadParameter(f"unknown tenant: {slug!r}")
    return UUID(str(row["id"]))


def _default_dir(slug: str) -> Path:
    return Path(f"./{slug}-config")


def _resolve_dir(raw: str, slug: str) -> Path:
    """The --dir flag, defaulting to ./<slug>-config (build.py path idiom)."""
    return Path(raw) if raw else _default_dir(slug)


def _parse_secret_flags(flags: list[str]) -> dict[str, str]:
    """Parse ``--secret NAME=value`` pairs (values never echoed or logged)."""
    secrets: dict[str, str] = {}
    for flag in flags:
        name, separator, value = flag.partition("=")
        if not separator or not name or not value:
            raise typer.BadParameter(
                "--secret needs NAME=value with a non-empty value (values are never printed)"
            )
        secrets[name] = value
    return secrets


def _print_plan(plan: ConfigPlan, *, verbose: bool = False) -> None:
    shown = [action for action in plan.actions if action.action != "noop" or verbose]
    if not shown:
        typer.echo("no changes")
        return
    for action in shown:
        if action.action == "delete" and not action.will_apply:
            typer.echo(f"DELETE {action.kind}:{action.identifier} ({action.detail})")
        elif action.action == "conflict":
            typer.echo(f"CONFLICT {action.kind}:{action.identifier} ({action.detail})")
        else:
            typer.echo(
                f"{action.action.upper()} {action.kind}:{action.identifier} ({action.detail})"
            )
    if plan.errors:
        for error in plan.errors:
            typer.echo(f"ERROR {error}")


@config_app.command("export")
def export_config(
    tenant: str = typer.Option(..., "--tenant", help="Tenant slug to export"),
    dir: str = typer.Option("", "--dir", help="Export directory (default ./<slug>-config)"),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Export one tenant's configuration to a directory of versioned YAML."""
    target = _resolve_dir(dir, tenant)
    owner_url = resolve_database_url(database_url)
    engine_url = owner_url
    written = asyncio.run(_export_flow(owner_url, engine_url, tenant, target))
    typer.echo(f"exported tenant {tenant!r} to {target} ({len(written)} files)")


async def _export_flow(owner_url: str, engine_url: str, slug: str, target: Path) -> list[str]:
    owner = await asyncpg.connect(owner_url, connection_class=CheckedConnection)
    try:
        tenant_id = await _tenant_id(owner, slug)
    finally:
        await owner.close()
    engine = await asyncpg.connect(engine_url, connection_class=CheckedConnection)
    try:
        config = await export_tenant(engine, tenant_id=tenant_id)
    finally:
        await engine.close()
    written = export_to_dir(config, target)
    assert config.combined_hash is not None
    typer.echo(f"metadata hash {config.combined_hash[:16]}")
    return written


@config_app.command("diff")
def diff_config(
    tenant: str = typer.Option(..., "--tenant", help="Tenant slug to compare against"),
    dir: str = typer.Option("", "--dir", help="Export directory (default ./<slug>-config)"),
    force: bool = typer.Option(
        False, "--force", help="Show conflicts as updates instead of blocking"
    ),
    verbose: bool = typer.Option(False, "--verbose", help="Show no-op items too"),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Diff an export directory against a tenant (dry run, never writes)."""
    target = _resolve_dir(dir, tenant)
    try:
        desired = load_from_dir(target)
    except ConfigFileError as exc:
        raise typer.BadParameter(str(exc)) from exc
    plan = asyncio.run(
        _plan_flow(
            resolve_database_url(database_url),
            resolve_database_url(database_url),
            tenant,
            desired,
            force=force,
            prune=False,
            secrets={},
        )
    )
    _print_plan(plan, verbose=verbose)
    if plan.errors:
        raise typer.Exit(code=1)


async def _plan_flow(
    owner_url: str,
    engine_url: str,
    slug: str,
    desired: TenantConfig,
    *,
    force: bool,
    prune: bool,
    secrets: dict[str, str],
) -> ConfigPlan:
    owner = await asyncpg.connect(owner_url, connection_class=CheckedConnection)
    try:
        tenant_id = await _tenant_id(owner, slug)
    finally:
        await owner.close()
    engine = await asyncpg.connect(engine_url, connection_class=CheckedConnection)
    try:
        return await plan_for_apply(
            engine, tenant_id=tenant_id, desired=desired, force=force, prune=prune, secrets=secrets
        )
    finally:
        await engine.close()


@config_app.command("apply")
def apply_config(
    tenant: str = typer.Option(..., "--tenant", help="Tenant slug to apply to"),
    dir: str = typer.Option("", "--dir", help="Export directory (default ./<slug>-config)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the plan without writing"),
    force: bool = typer.Option(
        False, "--force", help="Overwrite items the target changed since export"
    ),
    prune: bool = typer.Option(
        False, "--prune", help="Also delete target items absent in the export"
    ),
    secret: str = typer.Option(
        "",
        "--secret",
        help="One secret as NAME=value (for more, use environment variables; never printed)",
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Apply an export directory to a tenant (transactional per kind)."""
    target = _resolve_dir(dir, tenant)
    try:
        desired = load_from_dir(target)
    except ConfigFileError as exc:
        raise typer.BadParameter(str(exc)) from exc
    secrets = _parse_secret_flags([secret] if secret else [])
    owner_url = resolve_database_url(database_url)
    engine_url = owner_url
    plan = asyncio.run(
        _plan_flow(
            owner_url, engine_url, tenant, desired, force=force, prune=prune, secrets=secrets
        )
    )
    _print_plan(plan)
    if plan.errors:
        raise typer.Exit(code=1)
    if dry_run:
        return
    report = _applied(engine_url, plan, prune=prune, secrets=secrets)
    for kind, names in report.applied.items():
        for name in names:
            typer.echo(f"applied {kind}:{name}")
    for skipped in report.skipped:
        typer.echo(f"skipped {skipped}")
    if not report.ok:
        for error in report.errors:
            typer.echo(f"ERROR {error}")
        raise typer.Exit(code=1)
    if not report.applied:
        typer.echo("already up to date")


def _applied(
    engine_url: str, plan: ConfigPlan, *, prune: bool, secrets: dict[str, str]
) -> ApplyReport:
    """Apply ``plan``; a refusal, such as without the webhooks' key, ends with its sentence."""
    try:
        return asyncio.run(_apply_flow(engine_url, plan, prune=prune, secrets=secrets))
    except DomainError as exc:
        typer.echo(f"ERROR {exc}")
        typer.echo("Kinds that were applied before it stay. `erp config diff` shows what is left.")
        raise typer.Exit(code=1) from exc


def _module_instances() -> dict[str, Module]:
    """Installed ``Module`` objects for the ``modules`` kind hooks."""
    try:
        from erp_core.modules.discovery import discover_modules

        return dict(discover_modules())
    except Exception:
        return {}


async def _apply_flow(
    engine_url: str, plan: ConfigPlan, *, prune: bool, secrets: dict[str, str]
) -> ApplyReport:
    # An apply writes like the API does: the modules' write guards and the
    # services they ask are registered first (#443). A module that cannot
    # register stops the apply rather than writing unguarded.
    await build_engine_registries()
    # The tenant id was resolved from the slug during planning; the plan
    # is the authority here, so slugs cannot drift between plan and apply.
    engine = await asyncpg.connect(engine_url, connection_class=CheckedConnection)
    try:
        return await apply_plan(
            engine,
            tenant_id=plan.tenant_id,
            plan=plan,
            prune=prune,
            secrets=secrets,
            modules=_module_instances(),
        )
    finally:
        await engine.close()
