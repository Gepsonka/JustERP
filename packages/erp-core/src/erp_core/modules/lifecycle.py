"""Per-tenant activation service: apply plans and run lifecycle hooks.

``plan_enable`` / ``plan_disable`` in :mod:`erp_core.modules.activation`
are pure: they decide *what* to enable. This module does it: it inserts
or re-enables the ``meta.tenant_module`` rows in dependency order and
runs ``Module.on_install`` for every module enabled for the first time
for the tenant, all in one transaction. A hook failure rolls the whole
enable back, naming the module.

Upgrades call ``Module.on_upgrade`` once per enabled tenant, one
transaction per tenant, collecting per-tenant success or failure so one
tenant never blocks the others.

Every enable path (the ``erp tenant`` CLI, the Apps API, the Platform
API, config-as-code ``modules`` kind) goes through here; no caller
inserts into ``meta.tenant_module`` directly.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from erp_core.data.connection import TenantConnection
from erp_core.data.publish import publishing_transaction
from erp_core.data.writes import NOW, Excluded, In, update_where, upsert_many
from erp_core.db import EngineConnection
from erp_core.error_text import error_message
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from erp_core.modules.activation import DisablePlan, EnablePlan
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.registration import Module
from erp_core.services import get_service_registry
from erp_core.tables import TENANT_MODULE

__all__ = [
    "EnableOutcome",
    "EngineTenantContext",
    "UpgradeTenantOutcome",
    "apply_disable_plan",
    "apply_enable_plan",
    "fetch_enabled_tenant_ids",
    "run_upgrade_for_tenant",
    "run_upgrade_for_tenants",
]


@dataclass(frozen=True, slots=True)
class EngineTenantContext:
    """Concrete :class:`TenantContext`: tenant id plus the transaction connection.

    The connection is the same one the enable/upgrade transaction runs on,
    scoped to the tenant (a :class:`~erp_core.data.TenantConnection`, like
    the engine's request transaction). Hooks use ``tenant_id`` to scope
    every write and ``connection`` to run it.
    """

    tenant_id: UUID
    connection: EngineConnection


@dataclass(frozen=True, slots=True)
class EnableOutcome:
    """What applying an enable plan did, in dependency order."""

    enabled: tuple[str, ...]
    installed_first_time: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UpgradeTenantOutcome:
    """Per-tenant result of a module upgrade (one transaction per tenant)."""

    tenant_id: UUID
    ok: bool
    error: str | None = None


def _scope(connection: EngineConnection, tenant_id: UUID) -> TenantConnection:
    """The connection scoped to ``tenant_id`` for the plan's statements and hooks."""
    return TenantConnection(connection, tenant_id)


def _forget_enabled_modules(*connections: EngineConnection) -> None:
    """Drop the transaction's enablement memo: module write hooks read it again."""
    for connection in connections:
        if isinstance(connection, TenantConnection):
            connection.forget_enabled_modules()


async def _ensure_module_services() -> None:
    """Register the modules' services unless this process already has.

    ``on_install`` asks other modules' services and writes through write
    hooks. The API registers them with the first request that needs them,
    which may come after this one (issue #443).
    """
    if get_service_registry().frozen:
        return
    from erp_core.registries import build_engine_registries

    await build_engine_registries()


async def apply_enable_plan(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    plan: EnablePlan,
    modules: Mapping[str, Module],
) -> EnableOutcome:
    """Enable ``plan.to_enable`` for ``tenant_id`` and run first-time hooks.

    Inserts or re-enables the ``meta.tenant_module`` rows in plan
    (dependency) order, then runs ``on_install`` for every module the
    tenant never had (no row yet), plus re-enabled modules whose class
    sets ``reinstall_on_enable = True`` — all in one transaction. A hook
    failure rolls everything back and raises :class:`ModuleActivationError`
    naming the module.
    """
    first_time: list[str] = []
    scoped = _scope(connection, tenant_id)
    # on_install seeds write entity tables, from any process (CLI, platform
    # routes): the kernel's catalog hooks must be in place first.
    await ensure_catalog_hooks(scoped)
    if any(name in modules for name in plan.to_enable):
        await _ensure_module_services()
    try:
        async with publishing_transaction(scoped):
            existing: dict[str, str] = {}
            if plan.to_enable:
                rows = await scoped.fetch(
                    "select module, state from meta.tenant_module"
                    " where tenant_id = $1 and module = any($2)",
                    tenant_id,
                    list(plan.to_enable),
                )
                existing = {str(row["module"]): str(row["state"]) for row in rows}
            await upsert_many(
                scoped,
                TENANT_MODULE,
                [{"module": name, "state": "enabled"} for name in dict.fromkeys(plan.to_enable)],
                conflict=["module"],
                update={"state": Excluded(), "updated_at": NOW},
            )
            # The on_install hooks below write with the new modules' write hooks.
            scoped.forget_enabled_modules()
            for name in plan.to_enable:
                module = modules.get(name)
                if module is None:
                    continue  # metadata-only or code not installed: no hook to run.
                had_row = name in existing
                reinstall = bool(getattr(module, "reinstall_on_enable", False))
                if had_row and not (existing.get(name) == "disabled" and reinstall):
                    continue
                if not had_row or reinstall:
                    first_time.append(name)
                ctx = EngineTenantContext(tenant_id=tenant_id, connection=scoped)
                try:
                    await module.on_install(ctx)
                except ModuleActivationError:
                    raise
                except Exception as exc:
                    raise ModuleActivationError(
                        f"module {name!r} on_install failed for tenant {tenant_id}:"
                        f" {error_message(exc)}"
                    ) from exc
    finally:
        # Committed or rolled back: the caller's transaction reads enablement again.
        _forget_enabled_modules(connection, scoped)
    return EnableOutcome(enabled=tuple(plan.to_enable), installed_first_time=tuple(first_time))


async def apply_disable_plan(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    plan: DisablePlan,
) -> tuple[str, ...]:
    """Disable ``plan.to_disable`` for ``tenant_id`` (data kept, no hooks)."""
    scoped = _scope(connection, tenant_id)
    try:
        async with publishing_transaction(scoped):
            if plan.to_disable:
                await update_where(
                    scoped,
                    TENANT_MODULE,
                    {"state": "disabled", "updated_at": NOW},
                    {"module": In(plan.to_disable)},
                )
    finally:
        # Module write hooks in the caller's transaction pick up the change at once.
        _forget_enabled_modules(connection, scoped)
    return tuple(plan.to_disable)


async def fetch_enabled_tenant_ids(connection: EngineConnection, module_name: str) -> list[UUID]:
    """Tenant ids that have ``module_name`` enabled."""
    rows = await connection.fetch(
        "select tenant_id from meta.tenant_module where module = $1 and state = 'enabled'",
        module_name,
    )
    return [UUID(str(row["tenant_id"])) for row in rows]


async def run_upgrade_for_tenant(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    module: Module,
    from_version: str,
) -> None:
    """Run ``module.on_upgrade`` for one tenant in its own transaction.

    Raises :class:`ModuleActivationError` naming the module on failure;
    the tenant's transaction rolls back.
    """
    name = module.name or "<unknown>"
    # on_upgrade writes entity tables, from any process (CLI, platform
    # routes): the kernel's catalog hooks must be in place first.
    await ensure_catalog_hooks(_scope(connection, tenant_id))
    async with publishing_transaction(connection):
        connection = _scope(connection, tenant_id)
        ctx = EngineTenantContext(tenant_id=tenant_id, connection=connection)
        try:
            await module.on_upgrade(ctx, from_version)
        except ModuleActivationError:
            raise
        except Exception as exc:
            raise ModuleActivationError(
                f"module {name!r} on_upgrade failed for tenant {tenant_id}: {error_message(exc)}"
            ) from exc


async def run_upgrade_for_tenants(
    connection: EngineConnection,
    *,
    module: Module,
    from_version: str,
    tenant_ids: Sequence[UUID],
) -> list[UpgradeTenantOutcome]:
    """Run ``on_upgrade`` for every tenant, one transaction each.

    Keeps going after one tenant fails; the returned list reports
    per-tenant success or failure in the input order.
    """
    name = module.name or "<unknown>"
    outcomes: list[UpgradeTenantOutcome] = []
    for tenant_id in tenant_ids:
        try:
            await run_upgrade_for_tenant(
                connection, tenant_id=tenant_id, module=module, from_version=from_version
            )
        except ModuleActivationError as exc:
            outcomes.append(UpgradeTenantOutcome(tenant_id=tenant_id, ok=False, error=str(exc)))
        except Exception as exc:  # pragma: no cover - wrapped above, kept for safety
            outcomes.append(
                UpgradeTenantOutcome(
                    tenant_id=tenant_id,
                    ok=False,
                    error=(
                        f"module {name!r} on_upgrade failed for tenant {tenant_id}:"
                        f" {error_message(exc)}"
                    ),
                )
            )
        else:
            outcomes.append(UpgradeTenantOutcome(tenant_id=tenant_id, ok=True))
    return outcomes
