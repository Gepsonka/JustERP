"""Subscription cleanup as a write hook (issue #359, epic #364).

Deleting a subscription or disabling it (``active`` true to false) parks
its pending and failed deliveries as dead: they can no longer be signed
(the secret is gone with a deleted subscription) or should no longer go
out. The rule used to be a database trigger; it is now a webhooks-owned
after-write hook on ``webhooks.webhook_subscription``, so it runs in the
writer's transaction on every path that writes subscriptions (the
resource API, config-as-code apply, the module's own routes), for
tenants with the module enabled. One statement per batch and reason.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from erp_core.sdk import NOW, In, WriteEvent, update_where, write_hooks

from erp_webhooks.tables import DELIVERY_LOG, WEBHOOK_SUBSCRIPTION

__all__ = ["register_write_hooks", "subscription_cleanup"]

MODULE: Final = "webhooks"

#: Delivery states still waiting to go out.
_OPEN_STATUSES: Final = ["pending", "failed"]


async def subscription_cleanup(event: WriteEvent) -> None:
    """Mark the open deliveries of deleted or disabled subscriptions dead."""
    if event.op == "delete":
        gone = [change.old for change in event.changes if change.old is not None]
        await _park(event, [row["id"] for row in gone], "subscription deleted")
        return
    disabled = [
        change.new
        for change in event.changes
        if change.old is not None
        and change.new is not None
        and change.old.get("active")
        and not change.new.get("active")
    ]
    await _park(event, [row["id"] for row in disabled], "subscription disabled")


async def _park(event: WriteEvent, subscription_ids: list[UUID], reason: str) -> None:
    if not subscription_ids:
        return
    await update_where(
        event.connection,
        DELIVERY_LOG,
        {"status": "dead", "last_error": reason, "next_attempt_at": None, "updated_at": NOW},
        {"subscription_id": In(sorted(subscription_ids)), "status": In(_OPEN_STATUSES)},
    )


def register_write_hooks() -> None:
    """Register the cleanup as a webhooks-owned after-write hook (idempotent)."""
    known = write_hooks.registrations(WEBHOOK_SUBSCRIPTION.name, "after")
    if not any(registration.hook is subscription_cleanup for registration in known):
        write_hooks.register(
            WEBHOOK_SUBSCRIPTION, subscription_cleanup, when="after", module=MODULE
        )
