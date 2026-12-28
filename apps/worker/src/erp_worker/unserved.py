"""Says once which queues hold work that no worker takes (issue #597).

An installation chooses with ``WORKER_QUEUES`` what each worker serves. A queue
that all of them leave out fills up in silence. So every worker looks once, a
minute after its start: by then whoever serves a queue has begun.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from typing import Final

import asyncpg
from erp_core import queue as job_queue
from erp_core.db import cut_after

from erp_worker.database import CONNECT_SECONDS, is_away
from erp_worker.shutdown import first_of

__all__ = ["LOOK_AFTER_SECONDS", "report_unserved_queues"]

logger = logging.getLogger(__name__)

LOOK_AFTER_SECONDS: Final = 60.0


async def report_unserved_queues(
    pool: asyncpg.Pool,
    *,
    served: Collection[str],
    stop_event: asyncio.Event,
    after_seconds: float = LOOK_AFTER_SECONDS,
) -> None:
    """Log one line that names the queues, or nothing when all are served."""
    while True:
        await first_of(stop_event.wait(), seconds=after_seconds)
        if stop_event.is_set():
            return
        try:
            waiting = await _waiting(pool, served, after_seconds)
        except Exception as exc:
            if is_away(exc):
                continue  # the other loops say so; look again when it is back
            logger.exception("could not look for queues that nobody serves")
            return
        if waiting:
            logger.error(
                "no worker takes the work of these queues: %s. Add them to WORKER_QUEUES",
                ", ".join(f"{queue} ({number} waiting)" for queue, number in waiting.items()),
            )
        return


async def _waiting(pool: asyncpg.Pool, served: Collection[str], seconds: float) -> dict[str, int]:
    async with pool.acquire(timeout=CONNECT_SECONDS) as connection:
        with cut_after(connection, CONNECT_SECONDS):
            return {
                queue: number
                for queue in await job_queue.names(connection)
                if queue not in served
                and (number := await job_queue.neglected(connection, queue, seconds=seconds))
            }
