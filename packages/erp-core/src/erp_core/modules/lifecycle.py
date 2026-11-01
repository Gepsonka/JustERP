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
from typing import Any
from uuid import UUID

from erp_core.db import EngineConnection
from erp_core.modules.activation import DisablePlan, EnablePlan
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.registration import Module, TenantContext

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
    with ``app.tenant_id`` set transaction-locally (tenant-scoped like the
    engine's ``RequestContext``). Hooks use ``tenant_id`` to scope every
    write and ``connection`` to run it.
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


async def _scope(connection: EngineConnection, tenant_id: UUID) -> None:
    """Set the tenant context transaction-locally for hooks (RLS reads it)."""
    await connection.execute("select set_config('app.tenant_id', $1, true)", str(tenant_id))


def _check_tenant_context(value: Any) -> TenantContext:
    """Narrow a hook context for type-checkers (runtime is duck-typed)."""
    assert isinstance(value, EngineTenantContext) or hasattr(value, "tenant_id")
    return value  # type: ignore[return-value]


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
    async with connection.transaction():
        await _scope(connection, tenant_id)
        existing: dict[str, str] = {}
        if plan.to_enable:
            rows = await connection.fetch(
                "select module, state from meta.tenant_module"
                " where tenant_id = $1 and module = any($2)",
                tenant_id,
                list(plan.to_enable),
            )
            existing = {str(row["module"]): str(row["state"]) for row in rows}
        for name in plan.to_enable:
            await connection.execute(
                "insert into meta.tenant_module (tenant_id, module, state)"
                " values ($1, $2, 'enabled')"
                " on conflict (tenant_id, module) do update"
                " set state = 'enabled', updated_at = now()",
                tenant_id,
                name,
            )
        for name in plan.to_enable:
            module = modules.get(name)
            if module is None:
                continue  # metadata-only or code not installed: no hook to run.
            had_row = name in existing
            reinstall = bool(getattr(module, "reinstall_on_enable", False))
            if had_row and not (existing.get(name) == "disabled" and reinstall):
                continue
            if not had_row:
                first_time.append(name)
            elif reinstall:
                first_time.append(name)
            ctx: TenantContext = EngineTenantContext(tenant_id=tenant_id, connection=connection)
            _check_tenant_context(ctx)
            try:
                await module.on_install(ctx)
            except ModuleActivationError:
                raise
            except Exception as exc:
                raise ModuleActivationError(
                    f"module {name!r} on_install failed for tenant {tenant_id}: {exc}"
                ) from exc
    return EnableOutcome(enabled=tuple(plan.to_enable), installed_first_time=tuple(first_time))


async def apply_disable_plan(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    plan: DisablePlan,
) -> tuple[str, ...]:
    """Disable ``plan.to_disable`` for ``tenant_id`` (data kept, no hooks)."""
    async with connection.transaction():
        await _scope(connection, tenant_id)
        for name in plan.to_disable:
            await connection.execute(
                "update meta.tenant_module set state = 'disabled', updated_at = now()"
                " where tenant_id = $1 and module = $2",
                tenant_id,
                name,
            )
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
    async with connection.transaction():
        await _scope(connection, tenant_id)
        ctx: TenantContext = EngineTenantContext(tenant_id=tenant_id, connection=connection)
        _check_tenant_context(ctx)
        try:
            await module.on_upgrade(ctx, from_version)
        except ModuleActivationError:
            raise
        except Exception as exc:
            raise ModuleActivationError(
                f"module {name!r} on_upgrade failed for tenant {tenant_id}: {exc}"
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
                    error=f"module {name!r} on_upgrade failed for tenant {tenant_id}: {exc}",
                )
            )
        else:
            outcomes.append(UpgradeTenantOutcome(tenant_id=tenant_id, ok=True))
    return outcomes
