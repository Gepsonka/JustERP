"""The core module instance: makes ``modules/core`` discoverable.

``modules/core/module.yaml`` declares ``python_package: erp_core``; this
module is that package's entry point (``erp.modules`` group), so the core
module flows through discovery, resolution and registration like any other
module. Core contributes the webhook fan-out/delivery jobs and handlers
(issue #55) plus subscription write-path validation alongside its
metadata entities and migrations.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

__all__ = ["CoreModule", "module"]


class CoreModule(Module):
    """Base entities module: registers core jobs, hooks and routers."""

    name = "core"

    def register(self, ctx: RegistrationContext) -> None:
        from erp_core.webhooks import delivery as webhook_delivery
        from erp_core.webhooks import hooks as webhook_hooks

        ctx.jobs.load(webhook_delivery)
        ctx.hooks.register(
            "core.WebhookSubscription", "validate", webhook_hooks.validate_subscription
        )
        ctx.hooks.register(
            "core.WebhookSubscription", "before_insert", webhook_hooks.before_subscription_stored
        )
        ctx.hooks.register(
            "core.WebhookSubscription", "before_update", webhook_hooks.before_subscription_stored
        )
        ctx.hooks.register(
            "core.WebhookSubscription", "after_insert", webhook_hooks.after_subscription_stored
        )
        ctx.hooks.register(
            "core.WebhookSubscription", "after_update", webhook_hooks.after_subscription_stored
        )


module = CoreModule()
