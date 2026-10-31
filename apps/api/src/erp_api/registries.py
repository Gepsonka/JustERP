"""Engine registries for the API: controllers and hooks from installed modules.

``ARCHITECTURE.md`` §9.4, §10: the API builds one controller registry and
one hook registry at startup from the installed modules (entry-point
discovery, resolved and frozen by ``register_modules``) and passes them to
the generic resource routes. Tests inject their own registries through
``app.state.engine_registries`` to add hooks or controllers without
touching installed modules; when nothing is injected the process-wide
default built from discovery is used.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from erp_core.controllers import ControllerRegistry
from erp_core.hooks import HookRegistry
from erp_core.modules.discovery import discover_modules
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, RegistrationResult, register_modules
from fastapi import Request

__all__ = ["EngineRegistries", "build_engine_registries", "get_engine_registries"]


@dataclass(frozen=True, slots=True)
class EngineRegistries:
    """Frozen controller + hook registries the resource routes dispatch through."""

    controllers: ControllerRegistry
    hooks: HookRegistry
    order: tuple[str, ...] = ()
    dependencies: dict[str, tuple[str, ...]] = field(default_factory=dict)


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
        discovered = discover_modules()
        entries = {
            name: ModuleEntry(
                manifest=ModuleManifest(name=name, version="0"),
                module=module,
            )
            for name, module in discovered.items()
        }
    result: RegistrationResult = await register_modules(
        entries, strict_global_decorators=strict_global_decorators
    )
    return EngineRegistries(
        controllers=result.controllers,
        hooks=result.hooks,
        order=result.order,
        dependencies={name: tuple(deps) for name, deps in result.dependencies.items()},
    )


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
