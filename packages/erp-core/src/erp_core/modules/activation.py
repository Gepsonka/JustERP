"""Per-tenant enable/disable planning (``ARCHITECTURE.md`` §9.7).

Pure functions of (requested modules, currently enabled modules,
manifests): enabling resolves missing dependencies first and then
auto-enables every ``auto_install`` bridge whose triggers are all
enabled; disabling previews every enabled module that would also be
disabled (dependents plus bridges whose triggers break) and requires
confirmation. The kernel (``core``) is not a module (§9.11): it is never
listed, never enabled per tenant, and never appears in plans.

The CLI (``erp tenant enable/disable``) and the Apps API both plan
through here, so the preview the UI shows is exactly what apply does.
Nothing here touches the database; callers persist the returned plans
with ``meta.tenant_module`` state flips (data is always kept).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from erp_core.kernel import KERNEL_NAME
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.resolver import resolve, resolve_auto_install

__all__ = [
    "DisablePlan",
    "EnablePlan",
    "plan_disable",
    "plan_enable",
]


@dataclass(frozen=True, slots=True)
class EnablePlan:
    """Dependency-ordered enable list for a tenant (§9.7).

    ``to_enable`` lists the requested modules plus their missing
    dependencies plus newly triggered ``auto_install`` bridges, in
    dependency order, excluding modules the tenant already has enabled.
    ``already_enabled`` lists the requested modules that needed nothing.
    Applying the plan is idempotent: flipping every ``to_enable`` row to
    ``enabled`` twice changes nothing the second time.
    """

    to_enable: tuple[str, ...]
    already_enabled: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DisablePlan:
    """Cascade preview for disabling one tenant module (§9.7).

    ``to_disable`` starts with ``target`` and adds every enabled module
    that needs it (transitive dependents) plus every enabled bridge
    whose triggers stop being all enabled without it, in dependency
    order (the target first among equals is not guaranteed; callers
    must not rely on position). ``unaffected`` lists enabled modules
    that stay enabled. Data is kept for every disabled module; only the
    ``meta.tenant_module`` state flips.
    """

    target: str
    to_disable: tuple[str, ...]
    unaffected: tuple[str, ...]


def _closure(targets: Collection[str], manifests: Mapping[str, ModuleManifest]) -> set[str]:
    """``targets`` plus required and present-optional dependencies, transitively.

    ``core`` (the kernel, §9.11) is implicit: a legacy ``depends: [core]``
    entry resolves without a manifest and never enters the closure.
    """
    seen: set[str] = set()
    stack = list(targets)
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        if name == KERNEL_NAME:
            continue  # the kernel is always present: no manifest, no closure.
        manifest = manifests.get(name)
        if manifest is None:
            raise ModuleActivationError(
                f"Unknown module {name!r}: it is not in the distribution manifest "
                f"(no modules/{name}/module.yaml was loaded)."
            )
        seen.add(name)
        for requirement in (*manifest.requirements, *manifest.optional_requirements):
            if requirement.name == KERNEL_NAME:
                continue  # implicit kernel dependency (§9.11).
            if requirement.name not in manifests:
                if requirement.name in {req.name for req in manifests[name].requirements}:
                    raise ModuleActivationError(
                        f"Module {name!r} needs missing module {requirement.name!r}: "
                        f"install it before enabling {name!r}."
                    )
                continue  # absent optional dependency: ignored (§9.2)
            if requirement.name not in seen:
                stack.append(requirement.name)
    return seen


def plan_enable(
    requested: Collection[str],
    enabled: Collection[str],
    manifests: Mapping[str, ModuleManifest],
) -> EnablePlan:
    """Plan enabling ``requested`` for a tenant that has ``enabled``.

    Missing dependencies come first, then ``auto_install`` bridges whose
    triggers are all enabled once the request joins the enabled set (so
    enabling ``inventory`` when ``sales`` is already enabled auto-enables
    ``sales_inventory``). Modules already enabled are reported, not
    re-enabled. The kernel is never listed: it needs no enablement.

    :raises ModuleActivationError: A requested module is unknown or needs
        a module that is not available.
    """
    wanted = set(requested)
    unknown = sorted(name for name in wanted if name not in manifests)
    if unknown:
        raise ModuleActivationError(
            f"Unknown module(s) {', '.join(unknown)}: not in the distribution manifest."
        )
    needed = _closure(wanted, manifests)
    pool = set(enabled) | needed
    bridges = resolve_auto_install(pool, manifests)
    full = needed | bridges
    order = resolve(manifests).order
    enabled_set = set(enabled)
    to_enable = tuple(name for name in order if name in full and name not in enabled_set)
    already = tuple(sorted(set(requested) & enabled_set))
    return EnablePlan(to_enable=to_enable, already_enabled=already)


def plan_disable(
    target: str,
    enabled: Collection[str],
    manifests: Mapping[str, ModuleManifest],
) -> DisablePlan:
    """Plan disabling ``target`` for a tenant that has ``enabled``.

    Everything enabled that (transitively) needs ``target`` is disabled
    with it, plus every enabled ``auto_install`` bridge whose triggers
    stop being all enabled. The result is the fixed point: disabling the
    returned set never orphans another enabled module or leaves a bridge
    enabled without its triggers.

    :raises ModuleActivationError: ``target`` is unknown or not enabled
        for the tenant.
    """
    if target not in manifests:
        raise ModuleActivationError(
            f"Unknown module {target!r}: it is not in the distribution manifest."
        )
    enabled_set = set(enabled)
    if target not in enabled_set:
        raise ModuleActivationError(
            f"Module {target!r} is not enabled for this tenant: nothing to disable."
        )
    remaining = set(enabled_set)
    remaining.discard(target)
    changed = True
    while changed:
        changed = False
        for name in sorted(remaining):
            manifest = manifests.get(name)
            if manifest is None:
                continue  # enabled record without a manifest: leave alone
            needs = _closure({name}, manifests) - {name}
            triggers = manifest.auto_install_triggers()
            missing_dependency = not needs <= remaining
            broken_bridge = bool(triggers) and not all(trigger in remaining for trigger in triggers)
            if missing_dependency or broken_bridge:
                remaining.discard(name)
                changed = True
    dropping = enabled_set - remaining
    order = resolve(manifests).order
    to_disable = tuple(name for name in order if name in dropping)
    unaffected = tuple(sorted(remaining))
    return DisablePlan(target=target, to_disable=to_disable, unaffected=unaffected)
