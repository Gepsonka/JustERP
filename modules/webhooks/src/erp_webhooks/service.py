"""Database operations for webhook subscriptions and deliveries.

All queries run inside the caller's tenant-scoped engine transaction and
filter by ``tenant_id``, so tenant isolation holds for the API, hooks,
fan-out and the deliver job alike. Nothing here logs secrets: plaintext appears only as a
return value of :func:`provision_secret`, shown once by the API.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from erp_core.db import EngineConnection

from erp_webhooks.config import WebhookSettings
from erp_webhooks.secrets import decrypt_secret, encrypt_secret, generate_secret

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
    cipher = encrypt_secret(plaintext, settings)
    await connection.execute(
        "INSERT INTO webhooks.webhook_secret (subscription_id, tenant_id, secret_cipher)"
        " VALUES ($1, $2, $3)"
        " ON CONFLICT (subscription_id) DO UPDATE"
        " SET secret_cipher = EXCLUDED.secret_cipher,"
        "     tenant_id = EXCLUDED.tenant_id,"
        "     rotated_at = now()",
        subscription_id,
        tenant_id,
        cipher,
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


async def create_delivery(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    event_id: UUID,
    event_type: str,
    delivery_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> tuple[UUID, bool]:
    """Insert a pending delivery row; idempotent on (subscription, event).

    Returns ``(delivery_id, created)``: ``created`` is ``False`` when the
    row already existed (fan-out retried), in which case the caller must
    not enqueue a duplicate job.
    """
    resolved = (
        delivery_id if delivery_id is not None else delivery_id_for(subscription_id, event_id)
    )
    row = await connection.fetchrow(
        "INSERT INTO webhooks.delivery_log"
        " (tenant_id, subscription_id, event_id, delivery_id, event_type, status, payload)"
        " VALUES ($1, $2, $3, $4, $5, 'pending', $6::jsonb)"
        " ON CONFLICT (subscription_id, event_id) DO NOTHING"
        " RETURNING delivery_id",
        tenant_id,
        subscription_id,
        event_id,
        resolved,
        event_type,
        json.dumps(dict(payload) if payload is not None else {}),
    )
    if row is None:
        existing = await connection.fetchval(
            "SELECT delivery_id FROM webhooks.delivery_log"
            " WHERE subscription_id = $1 AND event_id = $2 AND tenant_id = $3",
            subscription_id,
            event_id,
            tenant_id,
        )
        return UUID(str(existing)), False
    return UUID(str(row["delivery_id"])), True


async def lock_delivery(
    connection: EngineConnection, *, tenant_id: UUID, delivery_id: UUID
) -> dict[str, Any] | None:
    """Load a delivery row locked for update (serializes concurrent runs)."""
    row = await connection.fetchrow(
        "SELECT d.id, d.tenant_id, d.subscription_id, d.event_id, d.delivery_id,"
        " d.event_type, d.status, d.attempts, d.payload, d.created_at,"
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
    await connection.execute(
        "UPDATE webhooks.delivery_log"
        " SET attempts = attempts + 1,"
        "     status = 'failed',"
        "     last_status_code = $2,"
        "     last_error = $3,"
        "     last_response = $4,"
        "     next_attempt_at = COALESCE($5::timestamptz, next_attempt_at),"
        "     updated_at = now()"
        " WHERE id = $1 AND tenant_id = $6",
        delivery_row_id,
        status_code,
        (error or "")[:1000],
        (response_body or b"")[:4000].decode("utf-8", errors="replace"),
        next_attempt_at,
        tenant_id,
    )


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
    await connection.execute(
        "UPDATE webhooks.delivery_log"
        " SET attempts = attempts + 1,"
        "     status = $2,"
        "     last_status_code = $3,"
        "     last_error = $4,"
        "     last_response = $5,"
        "     next_attempt_at = NULL,"
        "     updated_at = now()"
        " WHERE id = $1 AND tenant_id = $6",
        delivery_row_id,
        status,
        status_code,
        (error or "")[:1000],
        (response_body or b"")[:4000].decode("utf-8", errors="replace"),
        tenant_id,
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
        "SELECT delivery_id, event_id, event_type, status, attempts,"
        " next_attempt_at, last_status_code, last_error, created_at, updated_at"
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
    so the receiver still dedupes.
    """
    row = await connection.fetchrow(
        "UPDATE webhooks.delivery_log"
        " SET status = 'pending', next_attempt_at = now(), updated_at = now()"
        " WHERE delivery_id = $1 AND tenant_id = $2"
        " RETURNING id, subscription_id, event_id, event_type, status",
        delivery_id,
        tenant_id,
    )
    if row is None:
        raise LookupError(f"unknown delivery {delivery_id}")
    return dict(row), uuid4()


async def cancel_subscription_deliveries(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    reason: str,
) -> int:
    """Mark non-terminal deliveries dead (disable/delete path, trigger use)."""
    status = await connection.execute(
        "UPDATE webhooks.delivery_log"
        " SET status = 'dead', last_error = $3, next_attempt_at = NULL,"
        "     updated_at = now()"
        " WHERE tenant_id = $1 AND subscription_id = $2"
        "   AND status NOT IN ('succeeded', 'dead')",
        tenant_id,
        subscription_id,
        reason[:1000],
    )
    return int(status.split()[-1])


async def prune_deliveries(
    connection: EngineConnection, *, tenant_id: UUID, retention_days: int
) -> int:
    """Delete the tenant's terminal delivery rows older than ``retention_days``."""
    status = await connection.execute(
        "DELETE FROM webhooks.delivery_log"
        " WHERE tenant_id = $2 AND status IN ('succeeded', 'dead')"
        "   AND updated_at < now() - make_interval(days => $1)",
        retention_days,
        tenant_id,
    )
    return int(status.split()[-1])


__all__ += ["STATUS_DEAD", "STATUS_FAILED", "STATUS_PENDING", "STATUS_SUCCEEDED"]
