"""Semver dependency resolution and topological ordering.

Given the validated manifests of every installed module, :func:`resolve`
checks that each ``depends`` entry names an installed module with a
satisfying version, that each present ``optional_depends`` entry does too
(absent optional dependencies are simply ignored), and returns the modules
in dependency order: dependencies first, deterministic (alphabetical
tie-break), ready for :func:`erp_core.modules.registration.register_modules`.

Every problem is a startup error with the module name, the offending
declaration, and the fix: :class:`MissingModuleError`,
:class:`VersionConflictError`, or :class:`DependencyCycleError` (with the
full cycle path).

``auto_install`` bridge resolution (:func:`resolve_auto_install`) is a pure
function of the enabled set: given the enabled modules, it returns the
bridge modules whose triggers are all enabled, iterated to a fixed point
so chained bridges resolve.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from packaging.version import Version  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)

from erp_core.modules.errors import (
    DependencyCycleError,
    MissingModuleError,
    ModuleResolutionError,
    VersionConflictError,
)
from erp_core.modules.manifest import ModuleManifest

__all__ = [
    "ModuleResolutionError",
    "ResolvedModules",
    "resolve",
    "resolve_auto_install",
]


@dataclass(frozen=True, slots=True)
class ResolvedModules:
    """Dependency order plus the combined dependency edges used for it.

    ``order`` lists module names dependencies-first; ``dependencies`` maps
    each module to its required plus present-optional dependency names
    (sorted), which is what the controller, hook and service freezes check
    against.
    """

    order: tuple[str, ...]
    dependencies: dict[str, tuple[str, ...]]


def resolve(manifests: Mapping[str, ModuleManifest]) -> ResolvedModules:
    """Check versions and return the dependency order for ``manifests``.

    :param manifests: Module name to validated manifest for every installed module.
    :raises MissingModuleError: A ``depends`` entry names a module that is
        not installed (optional dependencies may be absent).
    :raises VersionConflictError: An installed module version does not
        satisfy the declared specifier (required or present-optional).
    :raises DependencyCycleError: No valid order exists; the message shows
        the cycle path.
    """
    edges = _dependency_edges(manifests)
    return ResolvedModules(
        order=tuple(_topological_order(edges)),
        dependencies={name: tuple(sorted(deps)) for name, deps in edges.items()},
    )


def _dependency_edges(manifests: Mapping[str, ModuleManifest]) -> dict[str, set[str]]:
    """Required plus present-optional dependency names per module, all checked.

    ``core`` (the kernel, §9.11) is implicit: a legacy ``depends: [core]``
    entry needs no manifest and adds no edge.
    """
    from erp_core.kernel import KERNEL_NAME

    edges: dict[str, set[str]] = {name: set() for name in manifests}
    for name in sorted(manifests):
        manifest = manifests[name]
        for requirement in manifest.requirements:
            target = requirement.name
            if target == KERNEL_NAME:
                continue  # implicit kernel dependency (§9.11).
            if target not in manifests:
                raise MissingModuleError(
                    f"Module '{name}' depends on missing module '{target}' "
                    f"(declared as '{requirement}'). Install the '{target}' module "
                    f"or remove the entry from modules/{name}/module.yaml."
                )
            installed = Version(manifests[target].version)
            if installed not in requirement.specifier:
                raise VersionConflictError(
                    f"Module '{name}' requires '{requirement}' but installed "
                    f"version of '{target}' is '{installed}'. Upgrade '{target}' "
                    f"or relax the specifier in modules/{name}/module.yaml."
                )
            edges[name].add(target)
        for requirement in manifest.optional_requirements:
            target = requirement.name
            if target == KERNEL_NAME:
                continue  # implicit kernel dependency (§9.11).
            if target not in manifests:
                continue  # optional and absent: no edge, no check (ARCH 9.2)
            installed = Version(manifests[target].version)
            if installed not in requirement.specifier:
                raise VersionConflictError(
                    f"Module '{name}' optionally depends on '{target}' as "
                    f"'{requirement}' but installed version is '{installed}'. "
                    f"Upgrade '{target}' or relax the specifier in "
                    f"modules/{name}/module.yaml."
                )
            edges[name].add(target)
    return edges


def _topological_order(edges: Mapping[str, set[str]]) -> list[str]:
    """Kahn's algorithm, dependencies first, alphabetical for determinism."""
    remaining = {name: set(deps) for name, deps in edges.items()}
    order: list[str] = []
    ready = sorted(name for name, deps in remaining.items() if not deps)
    while ready:
        name = ready.pop(0)
        order.append(name)
        for other in sorted(remaining):
            if name in remaining[other]:
                remaining[other].discard(name)
                if not remaining[other]:
                    ready.append(other)
        ready.sort()
    if len(order) != len(remaining):
        cycle = _find_cycle({name: deps for name, deps in remaining.items() if deps})
        raise DependencyCycleError(
            f"Dependency cycle detected: {' -> '.join(cycle)}. Break the cycle by "
            "removing a 'depends' entry from one of these modules."
        )
    return order


def _find_cycle(edges: Mapping[str, set[str]]) -> list[str]:
    """One cycle path through the leftover graph (there is always one)."""
    visited: set[str] = set()
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        if node in stack:
            return [*stack[stack.index(node) :], node]
        if node in visited:
            return None
        visited.add(node)
        stack.append(node)
        for dependency in sorted(edges.get(node, ())):
            found = visit(dependency)
            if found is not None:
                return found
        stack.pop()
        return None

    for start in sorted(edges):
        found = visit(start)
        if found is not None:
            return found
    return sorted(edges)  # unreachable; keeps mypy total without an assert


def resolve_auto_install(
    enabled: Collection[str], manifests: Mapping[str, ModuleManifest]
) -> set[str]:
    """Bridge modules that must also be enabled for ``enabled`` (pure function).

    A bridge module is selected when all its ``auto_install`` triggers are
    enabled (``True`` means every required dependency; a list means exactly
    those modules) and all its required dependencies are enabled. Selected
    bridges count as enabled for further bridges, so chained bridges resolve
    to a fixed point. Already-enabled modules are never in the result.

    :param enabled: Names of the modules enabled for the tenant.
    :param manifests: Every available module (only these can be selected).
    """
    pool = set(enabled)
    selected: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name in sorted(manifests):
            if name in pool or name in selected:
                continue
            manifest = manifests[name]
            triggers = manifest.auto_install_triggers()
            if not triggers:
                continue
            present_optionals = {
                req.name for req in manifest.optional_requirements if req.name in manifests
            }
            required = set(manifest.required_names) | present_optionals
            if all(trigger in pool for trigger in triggers) and all(
                dependency in pool for dependency in required
            ):
                selected.add(name)
                changed = True
        pool |= selected
    return selected
