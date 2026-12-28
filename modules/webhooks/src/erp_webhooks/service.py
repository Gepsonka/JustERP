"""Database operations for webhook subscriptions and deliveries.

All queries run inside the caller's tenant-scoped engine transaction and
filter by ``tenant_id``, so tenant isolation holds for the API, hooks,
fan-out and the deliver job alike. Nothing here logs secrets: plaintext appears only as a
return value of :func:`provision_secret`, shown once by the API.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from erp_core import errors
from erp_core.db import EngineConnection
from erp_core.sdk import (
    NOW,
    Cast,
    In,
    Increment,
    Lt,
    NotIn,
    NowMinus,
    delete_where,
    update,
    update_where,
    upsert,
)

from erp_webhooks.config import WebhookSettings
from erp_webhooks.secrets import (
    UnreadableSecretError,
    WebhookKeyError,
    decrypt_secret,
    encrypt_secret,
    generate_secret,
)
from erp_webhooks.tables import DELIVERY_LOG, store_secret

__all__ = [
    "SUBSCRIPTION_ENTITY",
    "cancel_subscription_deliveries",
    "create_delivery",
    "delivery_id_for",
    "get_delivery",
    "get_secret",
    "get_subscription",
    "list_deliveries",
    "lock_delivery",
    "mark_attempt",
    "mark_terminal",
    "matching_subscriptions",
    "provision_secret",
    "prune_deliveries",
    "redeliver",
]

#: Metadata entity backing the subscription admin UI.
SUBSCRIPTION_ENTITY: Final[str] = "webhooks.WebhookSubscription"

#: Delivery statuses (``ARCHITECTURE.md`` §13.4).
STATUS_PENDING: Final[str] = "pending"
STATUS_SUCCEEDED: Final[str] = "succeeded"
STATUS_FAILED: Final[str] = "failed"
STATUS_DEAD: Final[str] = "dead"
TERMINAL_STATUSES: Final[tuple[str, ...]] = (STATUS_SUCCEEDED, STATUS_DEAD)

#: Why a delivery that was still due is not sent any more.
CONTENT_GONE: Final[str] = "its content was removed before it was sent"
#: Why a delivery that nobody made in time is not sent any more. A person can
#: still send it again.
EXPIRED: Final[str] = "expired: it waited for more than 24 hours, so it was not sent"


def delivery_id_for(subscription_id: UUID, event_id: UUID) -> UUID:
    """Stable delivery id for one subscription + event (at-least-once).

    Retries reuse the same id, so a receiver dedupes on ``X-ERP-Delivery``
    even when the worker redelivers.
    """
    return uuid5(NAMESPACE_URL, f"erp:webhook-delivery:{subscription_id}:{event_id}")


async def get_subscription(
    connection: EngineConnection, *, tenant_id: UUID, subscription_id: UUID
) -> dict[str, Any] | None:
    """One subscription row for this tenant, or ``None``."""
    row = await connection.fetchrow(
        "SELECT id, tenant_id, name, title, target_url, event_types, active"
        " FROM webhooks.webhook_subscription WHERE id = $1 AND tenant_id = $2",
        subscription_id,
        tenant_id,
    )
    return dict(row) if row is not None else None


async def matching_subscriptions(
    connection: EngineConnection, *, tenant_id: UUID, event_type: str
) -> list[dict[str, Any]]:
    """Active subscriptions with a provisioned secret matching ``event_type``.

    ``'*'`` in ``event_types`` subscribes to everything; secret-less
    subscriptions are skipped (they cannot be signed — rotating a secret
    activates them).
    """
    rows = await connection.fetch(
        "SELECT s.id, s.tenant_id, s.name, s.target_url, s.event_types"
        " FROM webhooks.webhook_subscription AS s"
        " JOIN webhooks.webhook_secret AS k"
        "   ON k.subscription_id = s.id AND k.tenant_id = s.tenant_id"
        " WHERE s.tenant_id = $1 AND s.active"
        "   AND ($2 = ANY(s.event_types) OR '*' = ANY(s.event_types))",
        tenant_id,
        event_type,
    )
    return [dict(row) for row in rows]


async def provision_secret(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    settings: WebhookSettings,
) -> str:
    """Generate, store (encrypted) and return a fresh secret — shown once."""
    plaintext = generate_secret()
    await store_secret(
        connection,
        tenant_id=tenant_id,
        subscription_id=subscription_id,
        cipher=encrypt_secret(plaintext, settings),
    )
    return plaintext


async def has_secret(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
) -> bool:
    """Whether a signing secret is provisioned (never returns the secret)."""
    return (
        await connection.fetchval(
            "SELECT exists(SELECT 1 FROM webhooks.webhook_secret"
            " WHERE subscription_id = $1 AND tenant_id = $2)",
            subscription_id,
            tenant_id,
        )
        or False
    )


async def get_secret(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    settings: WebhookSettings,
) -> str | None:
    """Decrypt the stored secret for signing, or ``None`` when absent."""
    cipher = await connection.fetchval(
        "SELECT secret_cipher FROM webhooks.webhook_secret"
        " WHERE subscription_id = $1 AND tenant_id = $2",
        subscription_id,
        tenant_id,
    )
    if cipher is None:
        return None
    return decrypt_secret(str(cipher), settings)


async def can_read_secret(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    settings: WebhookSettings,
) -> bool:
    """Whether there is a signing secret that the server's key opens."""
    try:
        secret = await get_secret(
            connection, tenant_id=tenant_id, subscription_id=subscription_id, settings=settings
        )
    except (WebhookKeyError, UnreadableSecretError):
        return False
    return secret is not None


async def create_delivery(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    event_id: UUID,
    event_type: str,
    delivery_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
    records: Sequence[str] = (),
    emptied: bool = False,
) -> tuple[UUID, bool]:
    """Insert a pending delivery row; idempotent on (subscription, event).

    Returns ``(delivery_id, created)``: ``created`` is ``False`` when the
    row already existed (fan-out retried), in which case the caller must
    not enqueue a duplicate job. ``records`` names whose values the payload
    has. An event that was ``emptied`` before is logged, but never sent.
    """
    resolved = (
        delivery_id if delivery_id is not None else delivery_id_for(subscription_id, event_id)
    )
    row = await upsert(
        connection,
        DELIVERY_LOG,
        {
            "subscription_id": subscription_id,
            "event_id": event_id,
            "delivery_id": resolved,
            "event_type": event_type,
            "status": STATUS_DEAD if emptied else STATUS_PENDING,
            "last_error": CONTENT_GONE if emptied else None,
            "records": list(records),
            "emptied_at": NOW if emptied else None,
            "payload": Cast(json.dumps(dict(payload) if payload is not None else {}), "jsonb"),
            "created_at": NOW,
            "updated_at": NOW,
        },
        conflict=["subscription_id", "event_id"],
        update=None,
        tenant_id=tenant_id,
    )
    if row is None:
        existing = await connection.fetchval(
            "SELECT delivery_id FROM webhooks.delivery_log"
            " WHERE subscription_id = $1 AND event_id = $2 AND tenant_id = $3",
            subscription_id,
            event_id,
            tenant_id,
        )
        if existing is None:
            raise errors.ConflictError(
                f"delivery for subscription {subscription_id} and event {event_id}"
                " could not be recorded"
            )
        return UUID(str(existing)), False
    return UUID(str(row["delivery_id"])), True


async def lock_delivery(
    connection: EngineConnection, *, tenant_id: UUID, delivery_id: UUID
) -> dict[str, Any] | None:
    """Load a delivery row locked for update (serializes concurrent runs)."""
    row = await connection.fetchrow(
        "SELECT d.id, d.tenant_id, d.emptied_at, d.subscription_id, d.event_id, d.delivery_id,"
        " d.event_type, d.status, d.attempts, d.payload, d.created_at,"
        " coalesce(d.next_attempt_at, d.created_at) < now() - interval '24 hours' AS expired,"
        " s.name AS subscription_name, s.target_url, s.active AS subscription_active"
        " FROM webhooks.delivery_log AS d"
        " JOIN webhooks.webhook_subscription AS s"
        "   ON s.id = d.subscription_id AND s.tenant_id = d.tenant_id"
        " WHERE d.delivery_id = $1 AND d.tenant_id = $2"
        " FOR UPDATE OF d",
        delivery_id,
        tenant_id,
    )
    return dict(row) if row is not None else None


async def mark_attempt(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    delivery_row_id: UUID,
    status_code: int | None,
    error: str | None,
    response_body: bytes | None,
    next_attempt_at: datetime | None = None,
) -> None:
    """Record a failed attempt (bounded fields, secret-free by construction)."""
    values: dict[str, Any] = {
        "attempts": Increment(1),
        "status": STATUS_FAILED,
        "last_status_code": status_code,
        "last_error": (error or "")[:1000],
        "last_response": (response_body or b"")[:4000].decode("utf-8", errors="replace"),
        "updated_at": NOW,
    }
    if next_attempt_at is not None:
        values["next_attempt_at"] = next_attempt_at
    await update(connection, DELIVERY_LOG, delivery_row_id, values, tenant_id=tenant_id)


async def mark_terminal(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    delivery_row_id: UUID,
    status: str,
    status_code: int | None = None,
    error: str | None = None,
    response_body: bytes | None = None,
) -> None:
    """Move a delivery to ``succeeded`` or ``dead`` with the final details."""
    if status not in TERMINAL_STATUSES:
        raise ValueError(f"terminal status must be one of {TERMINAL_STATUSES}")
    await update(
        connection,
        DELIVERY_LOG,
        delivery_row_id,
        {
            "attempts": Increment(1),
            "status": status,
            "last_status_code": status_code,
            "last_error": (error or "")[:1000],
            "last_response": (response_body or b"")[:4000].decode("utf-8", errors="replace"),
            "next_attempt_at": None,
            "updated_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def mark_unsent(
    connection: EngineConnection, *, tenant_id: UUID, delivery_row_id: UUID, error: str
) -> None:
    """Move a delivery to ``dead`` without sending it: no attempt, and the last answer stays."""
    await update(
        connection,
        DELIVERY_LOG,
        delivery_row_id,
        {
            "status": STATUS_DEAD,
            "last_error": error[:1000],
            "next_attempt_at": None,
            "updated_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def get_delivery(
    connection: EngineConnection, *, tenant_id: UUID, delivery_id: UUID
) -> dict[str, Any] | None:
    """One delivery with its subscription name for the admin log panel."""
    row = await connection.fetchrow(
        "SELECT d.delivery_id, d.event_id, d.event_type, d.status, d.attempts,"
        " d.next_attempt_at, d.last_status_code, d.last_error, d.last_response,"
        " d.created_at, d.updated_at, s.name AS subscription_name"
        " FROM webhooks.delivery_log AS d"
        " JOIN webhooks.webhook_subscription AS s"
        "   ON s.id = d.subscription_id AND s.tenant_id = d.tenant_id"
        " WHERE d.delivery_id = $1 AND d.tenant_id = $2",
        delivery_id,
        tenant_id,
    )
    return dict(row) if row is not None else None


async def list_deliveries(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Recent deliveries for one subscription, newest first (secret-free)."""
    rows = await connection.fetch(
        "SELECT delivery_id, event_id, event_type, status, attempts, next_attempt_at,"
        " last_status_code, last_error, emptied_at, created_at, updated_at"
        " FROM webhooks.delivery_log"
        " WHERE tenant_id = $1 AND subscription_id = $2"
        " ORDER BY created_at DESC, delivery_id DESC LIMIT $3",
        tenant_id,
        subscription_id,
        max(1, min(limit, 100)),
    )
    return [dict(row) for row in rows]


async def redeliver(
    connection: EngineConnection, *, tenant_id: UUID, delivery_id: UUID
) -> tuple[dict[str, Any], UUID]:
    """Reset a delivery to pending now; returns ``(row, new_event_id)``.

    The new runner message carries a fresh ``event_id`` so the claim row
    of the finished run cannot swallow it; ``delivery_id`` stays stable
    so the receiver still dedupes. A delivery without content is refused (409).
    """
    rows = await update_where(
        connection,
        DELIVERY_LOG,
        {"status": STATUS_PENDING, "next_attempt_at": NOW, "updated_at": NOW},
        {"delivery_id": delivery_id, "emptied_at": None},
        tenant_id=tenant_id,
    )
    if not rows:
        if await get_delivery(connection, tenant_id=tenant_id, delivery_id=delivery_id) is None:
            raise LookupError(f"unknown delivery {delivery_id}")
        refused = errors.ConflictError(
            "The content of this delivery was removed, so it cannot be sent again",
            code="content_gone",
        )
        refused.details["reason"] = "content_gone"
        raise refused
    row = rows[0]
    return {
        key: row[key] for key in ("id", "subscription_id", "event_id", "event_type", "status")
    }, uuid4()


async def cancel_subscription_deliveries(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    reason: str,
) -> int:
    """Mark non-terminal deliveries dead (disable/delete path)."""
    rows = await update_where(
        connection,
        DELIVERY_LOG,
        {
            "status": STATUS_DEAD,
            "last_error": reason[:1000],
            "next_attempt_at": None,
            "updated_at": NOW,
        },
        {"subscription_id": subscription_id, "status": NotIn(TERMINAL_STATUSES)},
        tenant_id=tenant_id,
    )
    return len(rows)


async def prune_deliveries(
    connection: EngineConnection, *, tenant_id: UUID, retention_days: int
) -> int:
    """Delete the tenant's terminal delivery rows older than ``retention_days``."""
    rows = await delete_where(
        connection,
        DELIVERY_LOG,
        {
            "status": In(TERMINAL_STATUSES),
            "updated_at": Lt(NowMinus(timedelta(days=retention_days))),
        },
        tenant_id=tenant_id,
    )
    return len(rows)


__all__ += ["STATUS_DEAD", "STATUS_FAILED", "STATUS_PENDING", "STATUS_SUCCEEDED"]
