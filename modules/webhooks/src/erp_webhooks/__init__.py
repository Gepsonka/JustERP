"""Outbound webhooks with signed deliveries (issues #55, #222).

The optional ``webhooks`` module owns the whole outbound-webhook feature:
the ``webhooks.WebhookSubscription`` entity, the signing secrets and the
delivery log (all in the ``webhooks`` schema), the SSRF guard, the fan-out
event handler, the delivery/prune jobs and the admin API routes. The
kernel only emits outbox events; without this module there is no table,
route, job, handler, entity, navigation entry or UI for webhooks
(``ARCHITECTURE.md`` §9.11: strict absence).
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

from erp_webhooks.config_kind import WEBHOOKS_KIND

__all__ = ["WebhooksModule", "module"]


class WebhooksModule(Module):
    """Optional outbound-webhook module: registers routes, hooks and jobs."""

    name = "webhooks"

    #: Subscriptions join configuration exports through the kernel kind
    #: interface (issue #224): the config engine picks this up whenever
    #: the ``config_as_code`` module is in the build, and simply ignores
    #: it otherwise (``uses: [config.kinds]`` in the manifest).
    config_kinds = (WEBHOOKS_KIND,)

    def register(self, ctx: RegistrationContext) -> None:
        """Register the module's routes, jobs and services."""
        from erp_webhooks import api as webhook_api
        from erp_webhooks import cleanup as webhook_cleanup
        from erp_webhooks import delivery as webhook_delivery
        from erp_webhooks import hooks as webhook_hooks
        from erp_webhooks.config import get_webhook_settings
        from erp_webhooks.secrets import log_unusable_key

        log_unusable_key(get_webhook_settings())

        # Delivery cleanup (issue #359): a webhooks-owned after-write hook.
        webhook_cleanup.register_write_hooks()
        ctx.routers.add(webhook_api.router)
        ctx.jobs.load(webhook_delivery)
        ctx.hooks.register(
            "webhooks.WebhookSubscription", "validate", webhook_hooks.validate_subscription
        )
        ctx.hooks.register(
            "webhooks.WebhookSubscription",
            "before_insert",
            webhook_hooks.before_subscription_stored,
        )
        ctx.hooks.register(
            "webhooks.WebhookSubscription",
            "before_update",
            webhook_hooks.before_subscription_stored,
        )
        ctx.hooks.register(
            "webhooks.WebhookSubscription",
            "after_insert",
            webhook_hooks.after_subscription_stored,
        )
        ctx.hooks.register(
            "webhooks.WebhookSubscription",
            "after_update",
            webhook_hooks.after_subscription_stored,
        )


module = WebhooksModule()
