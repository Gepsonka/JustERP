"""Engine registries: controllers, hooks, services and features from installed modules.

Part of the kernel's module system (moved here from the API app for the
module SDK, issue #347, so module code and the worker reach it without
importing ``erp_api``). ``ARCHITECTURE.md`` §9.4, §10: the API builds one controller registry and
one hook registry at startup from the installed modules (entry-point
discovery, resolved and frozen by ``register_modules``) and passes them to
the generic resource routes. Tests inject their own registries through
``app.state.engine_registries`` to add hooks or controllers without
touching installed modules; when nothing is injected the process-wide
default built from discovery is used.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import Request

from erp_core.controllers import ControllerRegistry
from erp_core.finished_files import FileSource
from erp_core.hooks import HookRegistry
from erp_core.modules.discovery import discover_modules
from erp_core.modules.features import (
    FeatureRegistry,
    set_feature_manifests,
    set_feature_registry,
)
from erp_core.modules.manifest import ModuleManifest, load_manifest
from erp_core.modules.registration import (
    Module,
    ModuleEntry,
    RegistrationResult,
    register_modules,
)
from erp_core.services import ServiceRegistry, set_service_registry

__all__ = [
    "EngineRegistries",
    "build_engine_registries",
    "get_engine_registries",
    "module_entries",
    "publish_registries",
]


@dataclass(frozen=True, slots=True)
class EngineRegistries:
    """Frozen registries the resource routes dispatch through.

    Controllers and hooks stay the hot path; ``services`` backs
    ``ctx.services`` (``optional`` never raises for an absent provider),
    ``features`` backs ``ctx.features`` (graceful degradation, §9.12),
    ``manifests`` feeds ``uses`` fallback lookup plus the features
    endpoint, and ``files`` has what each module offers on the page "My
    files". These default to empty so test-injected overrides keep working
    without them.
    """

    controllers: ControllerRegistry
    hooks: HookRegistry
    order: tuple[str, ...] = ()
    dependencies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    services: ServiceRegistry = field(default_factory=ServiceRegistry)
    features: FeatureRegistry = field(default_factory=FeatureRegistry)
    manifests: dict[str, ModuleManifest] = field(default_factory=dict)
    files: Mapping[str, FileSource] = field(default_factory=dict)


_DEFAULT: EngineRegistries | None = None
_DEFAULT_LOCK = asyncio.Lock()


async def build_engine_registries(
    entries: dict[str, ModuleEntry] | None = None,
    *,
    strict_global_decorators: bool = False,
) -> EngineRegistries:
    """Build and freeze registries from installed modules (or ``entries``).

    With no ``entries`` the modules come from ``erp.modules`` entry-point
    discovery — the same set ``erp modules install`` works with — each
    paired with a dependency-free manifest when the repo manifest is not
    available to the running app. Returns frozen registries ready for
    request-time ``get`` / ``dispatch``. ``strict_global_decorators``
    turns the global-decorator orphan warning into a startup error
    (``STRICT_GLOBAL_DECORATORS``, off by default).
    """
    if entries is None:
        entries = module_entries(discover_modules())
    result: RegistrationResult = await register_modules(
        entries, strict_global_decorators=strict_global_decorators
    )
    publish_registries(result)
    return EngineRegistries(
        controllers=result.controllers,
        hooks=result.hooks,
        order=result.order,
        dependencies={name: tuple(deps) for name, deps in result.dependencies.items()},
        services=result.services,
        features=result.features,
        manifests=dict(result.manifests),
        files=result.files,
    )


def module_entries(modules: Mapping[str, Module]) -> dict[str, ModuleEntry]:
    """Pair discovered modules with their manifests, as every process must.

    The manifest carries the dependencies (hooks on another module's entity
    need them) and the declared features; a module whose manifest is not
    shipped gets a blank one.
    """
    manifests = _load_runtime_manifests()
    return {
        name: ModuleEntry(
            manifest=manifests.get(name, ModuleManifest(name=name, version="0")),
            module=module,
        )
        for name, module in modules.items()
    }


def publish_registries(result: RegistrationResult) -> None:
    """Make ``result`` what ``ctx.features`` and ``ctx.services`` read in this process.

    Request code gets its registries passed in; worker jobs, event handlers and
    controller helpers use these. The API and the worker each call it once at
    startup.
    """
    set_feature_registry(result.features)
    set_feature_manifests(result.manifests)
    set_service_registry(result.services)


def _load_runtime_manifests() -> dict[str, ModuleManifest]:
    """Best-effort repo manifests for discovered modules (§9.12).

    The features a module declares in YAML (``provides.features``,
    ``uses`` fallbacks) reach the runtime registry only through these
    manifests; entry-point discovery alone carries no YAML. Search order
    mirrors the modules catalog (``JUSTERP_MODULES_DIR``, the image's
    ``/app/modules``, the checkout's ``modules/``). An unreadable
    manifest falls back to the blank one discovery used before, so boot
    never regresses where no YAML ships.
    """
    override = os.environ.get("JUSTERP_MODULES_DIR")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    candidates.append(Path("/app/modules"))
    candidates.append(Path(__file__).resolve().parents[4] / "modules")
    for directory in candidates:
        if directory.is_dir():
            modules_dir = directory
            break
    else:
        return {}
    manifests: dict[str, ModuleManifest] = {}
    for candidate in sorted(modules_dir.glob("*/module.yaml")):
        try:
            manifest = load_manifest(candidate)
        except Exception:  # noqa: S112 one unreadable item is skipped; the rest still load
            continue
        if manifest.name == candidate.parent.name:
            manifests[manifest.name] = manifest
    return manifests


async def get_engine_registries(request: Request) -> EngineRegistries:
    """Request-scoped registries: injected override or the process default."""
    override = getattr(request.app.state, "engine_registries", None)
    if isinstance(override, EngineRegistries):
        return override
    strict = bool(getattr(request.app.state, "strict_global_decorators", False))
    global _DEFAULT
    if _DEFAULT is None:
        async with _DEFAULT_LOCK:
            if _DEFAULT is None:
                _DEFAULT = await build_engine_registries(strict_global_decorators=strict)
    return _DEFAULT
