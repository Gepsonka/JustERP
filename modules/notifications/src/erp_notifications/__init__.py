"""Optional notifications module (issues #54, #225).

Owns the whole notification feature: the
``notifications.NotificationTemplate`` entity, the inbox and email
tables (all in the ``notifications`` schema), the template renderer,
the notify service behind the ``notifications.send`` feature, the SMTP
delivery job and the inbox API routes. The kernel only emits outbox
events and calls ``ctx.features``; without this module there is no
table, route, job, handler, entity, navigation entry or UI for
notifications (``ARCHITECTURE.md`` §9.11: strict absence).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from erp_core.modules.registration import Module, RegistrationContext, TenantContext

__all__ = ["NotificationsModule", "module"]


class NotificationsModule(Module):
    """Optional in-app + email notifications module."""

    name = "notifications"

    def register(self, ctx: RegistrationContext) -> None:
        """Register the module's routes, jobs and services."""
        from erp_notifications import alerts as notifications_alerts
        from erp_notifications import api as notifications_api
        from erp_notifications import delivery as notifications_delivery
        from erp_notifications import hooks as notifications_hooks
        from erp_notifications import service as notifications_service

        ctx.routers.add(notifications_api.router)
        ctx.jobs.load(notifications_delivery)
        ctx.jobs.load(notifications_alerts)
        ctx.hooks.register(
            "notifications.NotificationTemplate",
            "validate",
            notifications_hooks.validate_template,
        )
        ctx.hooks.register(
            "notifications.NotificationTemplate",
            "before_insert",
            notifications_hooks.before_template_stored,
        )
        ctx.hooks.register(
            "notifications.NotificationTemplate",
            "before_update",
            notifications_hooks.before_template_stored,
        )
        ctx.hooks.register(
            "notifications.NotificationTemplate",
            "after_insert",
            notifications_hooks.after_template_stored,
        )
        ctx.hooks.register(
            "notifications.NotificationTemplate",
            "after_update",
            notifications_hooks.after_template_stored,
        )

        async def send(
            connection: Any = None,
            *,
            tenant_id: UUID | str,
            template: str,
            context: Mapping[str, Any] | None = None,
            recipients: Sequence[Any] | None = None,
            user: Any | None = None,
            role: str | None = None,
            channels: Sequence[str] | None = None,
            link_entity: str | None = None,
            link_id: Any | None = None,
            link_page: str | None = None,
            records: Sequence[str] | None = None,
            # Feature-call convention: callers pass the engine connection
            # positionally (``ctx.features.call("notifications.send",
            # connection, ...)``) or as ``connection=``; the kernel's
            # comment mention path passes it positionally.
            **kwargs: Any,
        ) -> Any:
            """Run :func:`notify` on the caller's connection (feature fn)."""
            conn = connection if connection is not None else kwargs.get("connection")
            if conn is None:
                raise ValueError("notifications.send needs a database connection")
            tenant = tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id))
            return await notifications_service.notify(
                conn,
                tenant_id=tenant,
                template=template,
                context=context,
                recipients=recipients,
                user=user,
                role=role,
                channels=channels,
                link_entity=link_entity,
                link_id=link_id,
                link_page=link_page,
                records=records,
            )

        ctx.features.provide("notifications.send", send)
        ctx.features.provide("notifications.inbox")
        ctx.features.provide("notifications.email")

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed the shipped default template for the tenant (idempotent)."""
        from erp_core.sdk import upsert_many

        from erp_notifications import defaults
        from erp_notifications.service import NOTIFICATION_TEMPLATE

        rows: list[dict[str, Any]] = []
        for key in defaults.default_template_keys():
            default = defaults.get_default_template(key)
            if default is None:
                continue
            rows.append(
                {
                    "name": f"SYS-{key}",
                    "template_key": key,
                    "subject": str(default.get("subject", "")),
                    "body_text": str(default.get("body_text", "")),
                    "body_html": default.get("body_html"),
                    "channels": list(default.get("channels", ["in_app"])),
                    "link_entity": default.get("link_entity"),
                }
            )
        await upsert_many(
            tenant_ctx.connection,
            NOTIFICATION_TEMPLATE,
            rows,
            conflict=["template_key"],
            tenant_id=tenant_ctx.tenant_id,
        )

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Insert defaults a newer version ships (existing rows untouched)."""
        await self.on_install(tenant_ctx)


module = NotificationsModule()
