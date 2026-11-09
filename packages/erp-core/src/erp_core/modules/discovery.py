"""Entry-point discovery (``ARCHITECTURE.md`` section 9.3).

In-process modules are standard Python packages registering a ``Module``
instance in the ``erp.modules`` entry-point group, so installing a module
is ``pip install`` plus an install command. Discovery loads those instances
and pairs them with their ``module.yaml`` manifests; manifests without
installed code are simply not available yet (section 9.7), while code
without a manifest is a packaging bug and fails fast.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib.metadata import entry_points
from pathlib import Path

from erp_core.modules.errors import ModuleDiscoveryError, ModuleLoadError
from erp_core.modules.manifest import ModuleManifest, load_manifest
from erp_core.modules.registration import Module, ModuleEntry

__all__ = [
    "discover",
    "discover_modules",
    "load_repo_manifests",
    "pair_modules",
]

#: Entry-point group modules register their ``Module`` instance in (ARCH 9.3).
ENTRY_POINT_GROUP = "erp.modules"


def discover_modules(group: str = ENTRY_POINT_GROUP) -> dict[str, Module]:
    """Load ``Module`` instances from the entry-point ``group``.

    Entry-point names must match ``Module.name``. A group with no entry
    points yields an empty mapping.
    :raises ModuleLoadError: An entry point fails to import or does not
        expose a ``Module`` instance with a matching name.
    """
    # Runtime-installed module libraries live in the shared module store
    # (``$JUSTERP_MODULE_STORE/*/lib``) and are importable only after the
    # store joins ``sys.path`` — which must happen *before* entry points
    # are scanned, in every process (API and worker alike reload by
    # restarting, so discovery is the choke point that guarantees the order).
    from erp_core.modules.runtime import ensure_module_store_on_sys_path

    ensure_module_store_on_sys_path()
    found: dict[str, Module] = {}
    for entry_point in entry_points(group=group):
        try:
            loaded = entry_point.load()
        except Exception as exc:
            raise ModuleLoadError(
                f"Entry point '{entry_point.name}' ({entry_point.value}) in group "
                f"'{group}' failed to load: {exc}"
            ) from exc
        if not isinstance(loaded, Module):
            raise ModuleLoadError(
                f"Entry point '{entry_point.name}' in group '{group}' must expose a "
                f"Module instance, got {type(loaded).__name__} "
                f"({entry_point.value}). Export 'module = MyModule()'."
            )
        if loaded.name != entry_point.name:
            raise ModuleLoadError(
                f"Entry point '{entry_point.name}' in group '{group}' loaded a Module "
                f"named {loaded.name!r}: names must match."
            )
        if entry_point.name in found:
            raise ModuleDiscoveryError(
                f"Duplicate module '{entry_point.name}' in group '{group}': two "
                "distributions register the same entry-point name."
            )
        found[entry_point.name] = loaded
    return found


def load_repo_manifests(modules_dir: str | Path) -> dict[str, ModuleManifest]:
    """Read and validate every ``*/module.yaml`` under ``modules_dir``.

    :raises ManifestError: A manifest is invalid (see
        :func:`erp_core.modules.manifest.load_manifest`).
    """
    manifests: dict[str, ModuleManifest] = {}
    for manifest_path in sorted(Path(modules_dir).glob("*/module.yaml")):
        manifest = load_manifest(manifest_path)
        if manifest.name != manifest_path.parent.name:
            raise ModuleDiscoveryError(
                f"Manifest {manifest_path} declares name {manifest.name!r} but lives "
                f"in directory {manifest_path.parent.name!r}: the two must match."
            )
        if manifest.name in manifests:
            raise ModuleDiscoveryError(
                f"Duplicate module name {manifest.name!r}: {manifest_path} and the "
                "module it was first read from declare the same name."
            )
        manifests[manifest.name] = manifest
    return manifests


def pair_modules(
    instances: Mapping[str, Module], manifests: Mapping[str, ModuleManifest]
) -> dict[str, ModuleEntry]:
    """Join entry-point instances with manifests by module name.

    Manifests without installed code are ignored (not available yet,
    section 9.7); instances without a manifest fail fast.
    :raises ModuleDiscoveryError: Installed code has no manifest.
    """
    entries: dict[str, ModuleEntry] = {}
    for name, instance in instances.items():
        manifest = manifests.get(name)
        if manifest is None:
            raise ModuleDiscoveryError(
                f"Installed module '{name}' has no manifest: add "
                f"modules/{name}/module.yaml (name: {name}) declaring its version "
                "and dependencies."
            )
        entries[name] = ModuleEntry(manifest=manifest, module=instance)
    return entries


def discover(modules_dir: str | Path, *, group: str = ENTRY_POINT_GROUP) -> dict[str, ModuleEntry]:
    """Process-start discovery: entry points joined with repo manifests."""
    return pair_modules(discover_modules(group), load_repo_manifests(modules_dir))
