"""The core module instance: makes ``modules/core`` discoverable.

``modules/core/module.yaml`` declares ``python_package: erp_core``; this
module is that package's entry point (``erp.modules`` group), so the core
module flows through discovery, resolution and registration like any other
module. Core currently contributes no controllers, hooks, routers, jobs or
services of its own — its entities come from metadata and migrations — so
``register`` is intentionally a no-op until engine pieces move behind it.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

__all__ = ["CoreModule", "module"]


class CoreModule(Module):
    """Base entities module (partners, metadata plumbing, base migrations)."""

    name = "core"

    def register(self, ctx: RegistrationContext) -> None:
        return None


module = CoreModule()
