"""Ending the sessions of somebody who may not work anywhere any more (issue #397).

What keeps a deactivated or removed member out is the check of every request
(:func:`erp_core.db.require_open_membership`), at once and without asking the
sign-in service. Their sessions are ended as well, so that no old browser goes
on renewing tokens nobody accepts. That needs the sign-in service, which may be
away, so it is a job of its own, sent with the change that asks for it.

A session is the person's, not a tenant's. While they may still work in another
tenant it stays, and their next token names that one. The job may run much later:
a session that began after the change stays too, for somebody invited again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from erp_core import queue

__all__ = ["END_SESSIONS_JOB", "send_end_sessions", "works_somewhere"]

#: The worker's job (``erp_worker.sessions``).
END_SESSIONS_JOB: Final = "core.end_sessions"

_QUEUE: Final = "default"


async def send_end_sessions(connection: Any, *, tenant_id: UUID, user_id: UUID) -> None:
    """Have the person's sessions ended once the caller's transaction commits."""
    await queue.send(
        connection,
        _QUEUE,
        {
            "handler": END_SESSIONS_JOB,
            "tenant_id": str(tenant_id),
            "payload": {"args": [str(user_id), datetime.now(UTC).isoformat()]},
            "attempts": 0,
            # The person, not the tenant, is what this is about.
            queue.WHILE_SUSPENDED: True,
        },
    )


async def works_somewhere(connection: Any, user_id: UUID) -> bool:
    """Whether the person may work in any tenant, suspended ones included.

    ``connection`` belongs to no tenant: the question is asked across all of them.
    """
    return bool(
        await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM core.user_role r"
            " LEFT JOIN core.tenant_member m"
            " ON m.tenant_id = r.tenant_id AND m.user_id = r.user_id"
            " WHERE r.user_id = $1 AND COALESCE(m.is_active, TRUE))",
            user_id,
        )
    )
