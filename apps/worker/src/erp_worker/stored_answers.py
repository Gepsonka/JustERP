"""Delete expired answers of repeatable requests, ``core.idempotency_key`` (issue #550).

They are copies of records, so none may stay after its 7 days. This is a loop of
its own and no ``@scheduled`` job, because the scheduler leaves out suspended
tenants, and their answers expire too. Several workers may run it at once: each
takes rows that no other one holds.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Final

import asyncpg
from erp_core.db import CheckedConnection
from erp_core.kernel.stored_answers import delete_expired_answers

from erp_worker.runner import RunnerSettings

__all__ = ["INTERVAL_SECONDS", "PORTION", "delete_expired", "run_forever_cleanup"]

logger = logging.getLogger(__name__)

INTERVAL_SECONDS: Final = 600.0
#: Keys that one transaction deletes, so that no other write waits long.
PORTION: Final = 500


async def delete_expired(
    connection: asyncpg.Connection, *, stop_event: asyncio.Event, portion: int = PORTION
) -> int:
    """Delete all expired keys, portion by portion, until the worker stops; their number."""
    total = 0
    while not stop_event.is_set():
        deleted = await delete_expired_answers(connection, limit=portion)
        total += deleted
        if deleted < portion:
            break
    return total


async def run_forever_cleanup(
    *, stop_event: asyncio.Event, interval_seconds: float = INTERVAL_SECONDS
) -> None:
    """Delete what has expired at the start and then regularly, until ``stop_event`` is set."""
    settings = RunnerSettings()
    while not stop_event.is_set():
        try:
            connection = await asyncpg.connect(
                settings.database_url.get_secret_value(), connection_class=CheckedConnection
            )
            try:
                deleted = await delete_expired(connection, stop_event=stop_event)
            finally:
                await connection.close()
            if deleted:
                logger.info("deleted %d expired answer(s) of repeatable requests", deleted)
        except Exception:
            logger.exception("deleting expired answers failed; the next round tries again")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
