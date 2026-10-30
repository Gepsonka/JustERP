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
from erp_core.modules.registration import (
    BoundControllers,
    BoundHooks,
    BoundJobs,
    BoundRouters,
    BoundServices,
    HookRegistration,
    JobRegistration,
    Module,
    ModuleEntry,
    RegistrationContext,
    RegistrationResult,
    RouterRegistration,
    TenantContext,
    register_modules,
)
from erp_core.modules.resolver import (
    ResolvedModules,
    resolve,
    resolve_auto_install,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "BoundControllers",
    "BoundHooks",
    "BoundJobs",
    "BoundRouters",
    "BoundServices",
    "CoreModule",
    "DependencyCycleError",
    "HookRegistration",
    "JobRegistration",
    "ManifestError",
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
    "TenantContext",
    "VersionConflictError",
    "discover",
    "discover_modules",
    "find_repo_schema",
    "load_manifest",
    "load_repo_manifests",
    "pair_modules",
    "register_modules",
    "resolve",
    "resolve_auto_install",
    "validate_against_schema",
]
