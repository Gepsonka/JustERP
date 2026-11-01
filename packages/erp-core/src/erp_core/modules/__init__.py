"""Module system: discovery, dependency resolution and registration.

Entry-point discovery (``erp.modules`` group), ``module.yaml`` manifests
validated against ``schemas/module.schema.json``, semver dependency
resolution with topological ordering, process-start registration that
runs each ``Module.register`` in dependency order before freezing the
controller, hook and service registries (``ARCHITECTURE.md`` sections
9.2-9.7), and per-tenant activation that applies enable/disable plans
and runs ``on_install`` / ``on_upgrade`` (``ARCHITECTURE.md`` §9.7).
"""

from __future__ import annotations

from erp_core.modules.core import CoreModule
from erp_core.modules.discovery import (
    ENTRY_POINT_GROUP,
    discover,
    discover_modules,
    load_repo_manifests,
    pair_modules,
)
from erp_core.modules.errors import (
    DependencyCycleError,
    ManifestError,
    MissingModuleError,
    ModuleDefinitionError,
    ModuleDiscoveryError,
    ModuleError,
    ModuleLoadError,
    ModuleRegistrationError,
    ModuleResolutionError,
    VersionConflictError,
)
from erp_core.modules.lifecycle import (
    EnableOutcome,
    EngineTenantContext,
    UpgradeTenantOutcome,
    apply_disable_plan,
    apply_enable_plan,
    fetch_enabled_tenant_ids,
    run_upgrade_for_tenant,
    run_upgrade_for_tenants,
)
from erp_core.modules.manifest import (
    ModuleManifest,
    find_repo_schema,
    load_manifest,
    validate_against_schema,
)
from erp_core.modules.migrations import (
    MIGRATION_LOCK_KEY,
    MigrationChecksumError,
    MigrationResult,
    apply_module_migrations,
    ensure_migrations_table,
    migration_files,
    read_applied,
    sha256_bytes,
    sha256_file,
    verify_module_migrations,
)
from erp_core.modules.registration import (
    BoundControllers,
    BoundHooks,
    BoundJobs,
    BoundRouters,
    BoundServices,
    JobRegistration,
    Module,
    ModuleEntry,
    RegistrationContext,
    RegistrationResult,
    TenantContext,
    register_modules,
)
from erp_core.modules.resolver import (
    ResolvedModules,
    resolve,
    resolve_auto_install,
)
from erp_core.modules.routers import (
    DuplicateRouterPrefixError,
    RouterRegistration,
    RouterRegistry,
    RouterRegistryError,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "MIGRATION_LOCK_KEY",
    "BoundControllers",
    "BoundHooks",
    "BoundJobs",
    "BoundRouters",
    "BoundServices",
    "CoreModule",
    "DependencyCycleError",
    "DuplicateRouterPrefixError",
    "EnableOutcome",
    "EngineTenantContext",
    "JobRegistration",
    "ManifestError",
    "MigrationChecksumError",
    "MigrationResult",
    "MissingModuleError",
    "Module",
    "ModuleDefinitionError",
    "ModuleDiscoveryError",
    "ModuleEntry",
    "ModuleError",
    "ModuleLoadError",
    "ModuleManifest",
    "ModuleRegistrationError",
    "ModuleResolutionError",
    "RegistrationContext",
    "RegistrationResult",
    "ResolvedModules",
    "RouterRegistration",
    "RouterRegistry",
    "RouterRegistryError",
    "TenantContext",
    "UpgradeTenantOutcome",
    "VersionConflictError",
    "apply_disable_plan",
    "apply_enable_plan",
    "apply_module_migrations",
    "discover",
    "discover_modules",
    "ensure_migrations_table",
    "fetch_enabled_tenant_ids",
    "find_repo_schema",
    "load_manifest",
    "load_repo_manifests",
    "migration_files",
    "pair_modules",
    "read_applied",
    "register_modules",
    "resolve",
    "resolve_auto_install",
    "run_upgrade_for_tenant",
    "run_upgrade_for_tenants",
    "sha256_bytes",
    "sha256_file",
    "validate_against_schema",
    "verify_module_migrations",
]
