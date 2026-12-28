"""Engine-side job enqueue for the notifications module (issues #54, #225).

Shared by the notify service (the first ``notifications.send_email``) and the
delivery job (the next attempt), so the job's arguments are written in one place.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from erp_core import sdk

__all__ = ["SEND_JOB", "queue_email"]

#: ``@job`` performing one send attempt for one notification email.
SEND_JOB: Final[str] = "notifications.send_email"


async def queue_email(
    connection: Any,
    *,
    tenant_id: UUID,
    email_id: UUID,
    event_id: UUID | None = None,
    delay_seconds: int = 0,
) -> None:
    """Have the worker send the email, once the caller's transaction commits."""
    await sdk.enqueue_job(
        connection,
        queue="default",
        handler=SEND_JOB,
        tenant_id=tenant_id,
        args=[str(email_id)],
        event_id=event_id,
        delay_seconds=delay_seconds,
    )
