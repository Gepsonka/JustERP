"""Engine-side job enqueue for the notifications module (issues #54, #225).

Small ``queue.send`` wrapper shared by the notify service (initial
``notifications.send_email`` enqueue) and the delivery job (retry
re-enqueue). Lives here — not in the ``webhooks`` module — so the
notifications module never imports another optional module
(``ARCHITECTURE.md`` §9.11: no back doors). Same body shape as the
worker's ``enqueue_job`` so the consumers stay interchangeable.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

__all__ = ["enqueue_email_job"]


async def enqueue_email_job(
    connection: Any,
    *,
    queue: str,
    handler: str,
    tenant_id: UUID,
    payload: dict[str, Any] | None = None,
    event_id: UUID | None = None,
    delay_seconds: int = 0,
) -> int:
    """Enqueue a job on ``queue`` from any (engine or worker) connection."""
    body: dict[str, Any] = {
        "handler": handler,
        "tenant_id": str(tenant_id),
        "payload": dict(payload) if payload else {},
        "attempts": 0,
    }
    if event_id is not None:
        body["event_id"] = str(event_id)
    msg_id = await connection.fetchval(
        "SELECT queue.send($1::text, $2::jsonb, $3::integer)",
        queue,
        json.dumps(body),
        delay_seconds,
    )
    if msg_id is None:
        raise RuntimeError(f"queue.send returned no message id for job {handler}")
    return int(msg_id)
