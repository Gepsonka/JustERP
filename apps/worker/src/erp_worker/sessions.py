"""Ends the sessions of members who were deactivated or removed (issue #397).

Sent by the API with the change itself. See :mod:`erp_core.kernel.session_end`.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Final
from uuid import UUID

from erp_core import errors
from erp_core.events import TryLaterError
from erp_core.identity import get_identity_directory
from erp_core.jobs import job
from erp_core.kernel.session_end import END_SESSIONS_JOB, works_somewhere

from erp_worker.runner import DetachedContext

logger = logging.getLogger(__name__)

#: Seconds until the sign-in service is asked again after it did not answer.
RETRY_SECONDS: Final = 60


@job(name=END_SESSIONS_JOB, timeout=60.0, retries=5, transaction=False)
async def end_sessions(ctx: DetachedContext, user_id: str, before: str) -> None:
    """End the sessions the person had at ``before``, however long the sign-in service is away."""
    person = UUID(user_id)
    async with ctx.transaction() as tx:
        if await works_somewhere(tx.connection.unscoped, person):
            return
    try:
        ended = await get_identity_directory().revoke_sessions(
            person, before=datetime.fromisoformat(before)
        )
    except errors.IntegrationError as exc:
        logger.warning("could not end the sessions of user %s yet: %s", person, exc)
        raise TryLaterError(RETRY_SECONDS) from exc
    logger.info("ended %d session(s) of user %s", ended, person)
