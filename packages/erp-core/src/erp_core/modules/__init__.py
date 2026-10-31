"""Module system: discovery, dependency resolution and registration.

Entry-point discovery (``erp.modules`` group), ``module.yaml`` manifests
validated against ``schemas/module.schema.json``, semver dependency
resolution with topological ordering, and process-start registration that
runs each ``Module.register`` in dependency order before freezing the
controller, hook and service registries (``ARCHITECTURE.md`` sections
9.2-9.7).

Per-tenant enablement (``meta.tenant_module``) is out of scope: it needs
the database tables from issue #7. This package is free of database
access; ``on_install`` / ``on_upgrade`` exist for modules to implement but
nothing calls them yet.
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
    "VersionConflictError",
    "apply_module_migrations",
    "discover",
    "discover_modules",
    "ensure_migrations_table",
    "find_repo_schema",
    "load_manifest",
    "load_repo_manifests",
    "migration_files",
    "pair_modules",
    "read_applied",
    "register_modules",
    "resolve",
    "resolve_auto_install",
    "sha256_bytes",
    "sha256_file",
    "validate_against_schema",
    "verify_module_migrations",
]
