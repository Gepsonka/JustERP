"""The core module instance: makes ``modules/core`` discoverable.

``modules/core/module.yaml`` declares ``python_package: erp_core``; this
module is that package's entry point (``erp.modules`` group), so the core
module flows through discovery, resolution and registration like any other
module. The kernel itself (``ARCHITECTURE.md`` §9.11) owns no feature
registrations of its own: every feature — webhooks, notifications and the
business applications — is an optional module registering itself here.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

__all__ = ["CoreModule", "module"]


class CoreModule(Module):
    """Base entities module: the kernel registers no jobs, hooks or routers."""

    name = "core"

    def register(self, ctx: RegistrationContext) -> None:
        del ctx


module = CoreModule()
