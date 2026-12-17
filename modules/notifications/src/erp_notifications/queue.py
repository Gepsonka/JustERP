"""Engine-side job enqueue for the notifications module (issues #54, #225).

Small :func:`erp_core.queue.send` wrapper shared by the notify service (initial
``notifications.send_email`` enqueue) and the delivery job (retry
re-enqueue). Lives here — not in the ``webhooks`` module — so the
notifications module never imports another optional module
(``ARCHITECTURE.md`` §9.11: no back doors). Same body shape as the
worker's ``enqueue_job`` so the consumers stay interchangeable.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core import queue as job_queue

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
    return await job_queue.send(connection, queue, body, delay_seconds=delay_seconds)
