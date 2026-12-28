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
from erp_core.db import CheckedConnection, cut_after
from erp_core.kernel.stored_answers import delete_expired_answers

from erp_worker.database import CONNECT_SECONDS, Database, is_away
from erp_worker.runner import RunnerSettings

__all__ = ["INTERVAL_SECONDS", "PORTION", "delete_expired", "run_forever_cleanup"]

logger = logging.getLogger(__name__)

INTERVAL_SECONDS: Final = 600.0
#: Keys that one transaction deletes, so that no other write waits long.
PORTION: Final = 500
#: So long one round may take; the next one goes on where it was cut.
ROUND_SECONDS: Final = 600.0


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
    *,
    stop_event: asyncio.Event,
    interval_seconds: float = INTERVAL_SECONDS,
    database: Database | None = None,
) -> None:
    """Delete what has expired at the start and then regularly, until ``stop_event`` is set."""
    dsn = RunnerSettings().database_url.get_secret_value()
    link = (database or Database()).link("cleanup of stored answers", stop_event)
    while not stop_event.is_set():
        async with link.trying():
            await _clean_up(dsn, stop_event)
        if link.is_lost:
            continue  # it has waited
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)


async def _clean_up(dsn: str, stop_event: asyncio.Event) -> None:
    connection = await asyncpg.connect(
        dsn, timeout=CONNECT_SECONDS, connection_class=CheckedConnection
    )
    try:
        with cut_after(connection, ROUND_SECONDS):
            deleted = await delete_expired(connection, stop_event=stop_event)
        if deleted:
            logger.info("deleted %d expired answer(s) of repeatable requests", deleted)
    except Exception as exc:
        if is_away(exc):
            raise
        logger.exception("deleting expired answers failed; the next round tries again")
    finally:
        await connection.close(timeout=CONNECT_SECONDS)
