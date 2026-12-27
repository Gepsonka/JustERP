"""Shared database-level module engine (install/upgrade, issue #104 slice 2).

``ensure_modules`` is the forward-only engine both the CLI
(``erp modules install|upgrade``) and the platform API jobs call: for each
module in dependency order, verify checksums, apply pending
``migrations/*.sql`` files (tracked in ``meta.module_migrations``), sync
the module YAML into ``meta.*`` (which upserts ``meta.installed_module``
to ``installed``), then refresh customization orphan flags once.

``ordered_closure`` resolves the dependency order for targets plus what
they need, ending with them — the same order the CLI prints. Both are
idempotent: a repeat run with no new migrations and no YAML change
applies nothing and reports the current version.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import asyncpg

from erp_core.metadata.sync import MetadataError, SyncResult, sync_module_metadata
from erp_core.modules.errors import ModuleResolutionError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.migrations import (
    apply_module_migrations,
    verify_module_migrations,
)
from erp_core.modules.resolver import resolve
from erp_core.platform import is_valid_module_name
from erp_core.schema import check_modules, load_schema_catalog, patched_columns

__all__ = [
    "ModuleOutcome",
    "PlatformModuleError",
    "check_before_migrating",
    "ensure_modules",
    "ordered_closure",
]


class PlatformModuleError(ValueError):
    """A module operation failed validation (unknown name, bad closure)."""


@dataclass(frozen=True, slots=True)
class ModuleOutcome:
    """What ``ensure_modules`` did for one module."""

    module: str
    migrations_applied: int
    migration_files: int
    sync: SyncResult


def ordered_closure(targets: Sequence[str], manifests: Mapping[str, ModuleManifest]) -> list[str]:
    """Dependency order for ``targets`` plus everything they need.

    Raises :class:`PlatformModuleError` for malformed names, unknown
    modules, or unresolvable dependencies — before any name reaches the
    filesystem or SQL. Naming ``core`` is an error: the kernel is never
    installed.
    """
    from erp_core.kernel import KERNEL_NAME

    for name in targets:
        if not is_valid_module_name(name):
            raise PlatformModuleError(f"invalid module name: {name!r}")
        if name == KERNEL_NAME:
            raise PlatformModuleError(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); remove it from the module list."
            )
        if name not in manifests:
            raise PlatformModuleError(f"unknown module: {name!r}")
    try:
        order = resolve(manifests).order
    except ModuleResolutionError as exc:
        raise PlatformModuleError(f"cannot resolve module dependencies: {exc}") from exc
    wanted: set[str] = set()
    stack = list(targets)
    while stack:
        name = stack.pop()
        if name in wanted:
            continue
        if name == KERNEL_NAME:
            continue  # implicit kernel dependency (§9.11).
        manifest = manifests.get(name)
        if manifest is None:
            raise PlatformModuleError(f"unknown module: {name!r}")
        wanted.add(name)
        for req in (*manifest.requirements, *manifest.optional_requirements):
            if req.name == KERNEL_NAME:
                continue  # implicit kernel dependency (§9.11).
            if req.name not in manifests:
                if any(req.name == r.name for r in manifest.requirements):
                    raise PlatformModuleError(f"module {name!r} needs missing module {req.name!r}")
                continue
            if req.name not in wanted:
                stack.append(req.name)
    return [name for name in order if name in wanted]


async def check_before_migrating(
    conn: asyncpg.Connection,
    names: Sequence[str],
    manifests: Mapping[str, ModuleManifest],
    modules_dir: Path,
) -> None:
    """Refuse modules that break the link or patch rules, before their first migration.

    ``names`` is a whole :func:`ordered_closure`: a patch is checked against
    the entity it extends. Raises :class:`~erp_core.schema.SchemaError`, also
    for a column that an installed module's patch has added already.
    """
    catalog = load_schema_catalog(modules_dir.parent, names)
    rows = await conn.fetch(
        "select name from meta.installed_module where state <> 'available' and name <> all($1)",
        list(names),
    )
    taken = {
        column: other
        for other in sorted(str(row["name"]) for row in rows)
        for column in patched_columns(other, modules_dir / other, catalog)
    }
    check_modules(
        {name: (manifests[name], modules_dir / name) for name in names}, catalog, taken=taken
    )


async def ensure_modules(
    conn: asyncpg.Connection,
    names: Sequence[str],
    modules_dir: Path,
) -> tuple[dict[str, ModuleOutcome], list[str]]:
    """Apply pending migrations and sync metadata for ``names`` in order.

    ``conn`` is an owner-level connection (sees every tenant, is not
    tenant-scoped, like the CLI). ``names`` must already be in dependency order (see
    :func:`ordered_closure`), and to have passed
    :func:`check_before_migrating`. The kernel syncs separately via
    ``erp kernel sync`` (never through this path). Returns per-module
    outcomes plus warning lines (orphaned/revived customizations).
    Fail-fast: every targeted module is checksum-verified before anything
    is applied.
    """
    from erp_core.kernel import KERNEL_NAME
    from erp_core.metadata.customizations import announce_new_steps, load_module_steps

    for name in names:
        if not is_valid_module_name(name):
            raise PlatformModuleError(f"invalid module name: {name!r}")
        if name == KERNEL_NAME:
            raise PlatformModuleError(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); sync it with 'erp kernel sync'."
            )
    targets = [(name, modules_dir / name / "migrations") for name in names]
    await verify_module_migrations(conn, targets)
    outcomes: dict[str, ModuleOutcome] = {}
    warnings: list[str] = []
    steps_before = await load_module_steps(conn)
    for name in names:
        applied = await apply_module_migrations(conn, name, modules_dir / name / "migrations")
        warnings.extend(applied.warnings)
        try:
            # ``sync_module_metadata`` resolves YAML relative to the repo
            # root (``modules/<name>/...``), so pass the parent of the
            # modules directory, not the directory itself.
            result = await sync_module_metadata(name, conn=conn, repo_root=modules_dir.parent)
        except MetadataError as exc:
            raise PlatformModuleError(f"module {name}: {exc}") from exc
        outcomes[name] = ModuleOutcome(
            module=name,
            migrations_applied=len(applied.applied),
            migration_files=applied.total_files,
            sync=result,
        )
    try:
        from erp_core.metadata.customizations import refresh_orphan_flags

        orphan_report = await refresh_orphan_flags(conn)
    except asyncpg.UndefinedColumnError:
        orphan_report = {"orphaned": [], "revived": []}
    for row in orphan_report["orphaned"]:
        if row["kind"] == "workflow":
            warnings.append(
                f"APPROVALS BLOCKED for tenant {row['tenant_id'][:8]}: the workflow on"
                f" {row['target']} is invalid, so its documents cannot be submitted, cancelled"
                f" or moved until a Tenant Admin fixes it in the workflow designer:"
                f" {row['reason']}"
            )
            continue
        warnings.append(
            f"orphaned customization {row['tenant_id'][:8]}: "
            f"{row['kind']} on {row['target']}: {row['reason']}"
        )
    for row in orphan_report["revived"]:
        warnings.append(
            f"revived customization {row['tenant_id'][:8]}: "
            f"{row['kind']} on {row['target']} applies again"
        )
    for offer in await announce_new_steps(conn, steps_before):
        warnings.append(
            f"tenant {offer['tenant_id'][:8]}: the module's workflow on {offer['target']} now"
            f" offers {', '.join(offer['steps'])}. The tenant's own workflow works without it;"
            " a Tenant Admin can take it over in the workflow designer"
        )
    return outcomes, warnings
