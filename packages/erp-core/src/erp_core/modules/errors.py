"""Errors for module discovery, resolution and registration.

Every failure is a startup error: the loader fails fast with the module
name, the offending declaration, and what to do about it, instead of
booting a half-wired process.
"""

from __future__ import annotations

__all__ = [
    "DependencyCycleError",
    "DuplicateFeatureError",
    "ManifestError",
    "MissingModuleError",
    "ModuleActivationError",
    "ModuleDefinitionError",
    "ModuleDiscoveryError",
    "ModuleError",
    "ModuleLoadError",
    "ModuleRegistrationError",
    "ModuleResolutionError",
    "VersionConflictError",
]


class ModuleError(Exception):
    """Base class for all module-system errors."""


class ManifestError(ModuleError):
    """A module.yaml manifest is missing, unreadable, or invalid.

    Raised when the file cannot be read, is not a mapping, fails validation
    against ``schemas/module.schema.json``, or declares an unparsable
    version or dependency.
    """


class ModuleDiscoveryError(ModuleError):
    """Entry-point discovery found code without a manifest (or vice versa)."""


class ModuleLoadError(ModuleDiscoveryError):
    """An ``erp.modules`` entry point could not be imported or is not a Module."""


class ModuleActivationError(ModuleError):
    """A per-tenant enable/disable plan failed (§9.7).

    Raised for unknown modules, missing dependencies, disabling ``core``
    (always enabled), or disabling a module the tenant does not have
    enabled. Carries what the caller asked for and what to do instead.
    """


class ModuleDefinitionError(ModuleError):
    """A Module instance disagrees with its manifest or entry-point name."""


class ModuleResolutionError(ModuleError):
    """Base class for dependency resolution failures (missing, conflict, cycle)."""


class MissingModuleError(ModuleResolutionError):
    """A module depends on another module that is not installed."""


class VersionConflictError(ModuleResolutionError):
    """An installed module version does not satisfy a declared specifier."""


class DependencyCycleError(ModuleResolutionError):
    """The dependency graph contains a cycle; no valid registration order exists."""


class DuplicateFeatureError(ModuleError):
    """Two modules in the build provide the same feature id (§9.12).

    Every feature has exactly one provider: the second ``provides.features``
    entry (or ``ctx.features.provide`` call) for an id fails startup with
    both module names, so the conflict is fixed in the manifests instead of
    resolved by load order.
    """


class ModuleRegistrationError(ModuleError):
    """A module's ``register()`` failed or a registry rejected the composition."""
