"""The webhooks module's write targets and the shared secret write.

Kept apart from :mod:`erp_webhooks.service` so config-as-code
(:mod:`erp_webhooks.config_kind`) writes the same tables without importing
the delivery code and its crypto dependency.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from erp_core.db import EngineConnection
from erp_core.sdk import NOW, Excluded, Table, keeps_copies, upsert

__all__ = ["DELIVERY_LOG", "WEBHOOK_SECRET", "WEBHOOK_SUBSCRIPTION", "store_secret"]

WEBHOOK_SUBSCRIPTION: Final = Table(
    "webhooks.webhook_subscription",
    columns=(
        "name",
        "title",
        "target_url",
        "event_types",
        "active",
        "created_by",
        "modified_at",
        "version",
    ),
)
WEBHOOK_SECRET: Final = Table(
    "webhooks.webhook_secret",
    columns=("secret_cipher", "created_at", "rotated_at"),
    key=("subscription_id",),
)
DELIVERY_LOG: Final = Table(
    "webhooks.delivery_log",
    columns=(
        "subscription_id",
        "event_id",
        "delivery_id",
        "event_type",
        "payload",
        "status",
        "attempts",
        "next_attempt_at",
        "last_status_code",
        "last_error",
        "last_response",
        "records",
        "emptied_at",
        "created_at",
        "updated_at",
    ),
)
keeps_copies(DELIVERY_LOG, instead={"payload": "{}", "last_error": None, "last_response": None})


async def store_secret(
    connection: EngineConnection, *, tenant_id: UUID, subscription_id: UUID, cipher: str
) -> None:
    """Store (or rotate) a subscription's encrypted signing secret."""
    await upsert(
        connection,
        WEBHOOK_SECRET,
        {"subscription_id": subscription_id, "secret_cipher": cipher, "created_at": NOW},
        conflict=["subscription_id"],
        update={"secret_cipher": Excluded(), "rotated_at": NOW},
        tenant_id=tenant_id,
    )
