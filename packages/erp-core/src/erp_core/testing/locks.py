"""Hold row locks in a test, and know who waits behind them (issue #456).

A test for simultaneous requests must not hope that they overlap.
:func:`hold_rows` locks the rows they need first, so all of them have
started before any can go on; :meth:`RowQueue.waiting` returns once that
many transactions queue there.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import asyncpg

__all__ = ["RowQueue", "hold_rows"]

#: Behind the holder, or behind another transaction that is.
_WAITING = """
WITH RECURSIVE queue(pid) AS (
    SELECT $1::int
    UNION
    SELECT a.pid FROM pg_stat_activity a
    JOIN queue q ON q.pid = ANY (pg_blocking_pids(a.pid))
    WHERE a.datname = current_database()
)
SELECT count(*) - 1 FROM queue
"""


@dataclass(frozen=True, slots=True)
class RowQueue:
    """The transactions that wait for held rows."""

    _holder: int
    _observer: asyncpg.Connection

    async def waiting(self, count: int, *, seconds: float = 20) -> None:
        """Return once ``count`` transactions wait (``TimeoutError`` if they never do)."""
        async with asyncio.timeout(seconds):
            # Polled: a backend that queues on a lock raises no event to await.
            while await self._observer.fetchval(_WAITING, self._holder) < count:  # noqa: ASYNC110
                await asyncio.sleep(0.02)


@asynccontextmanager
async def hold_rows(dsn: str, query: str, *args: object) -> AsyncIterator[RowQueue]:
    """Hold the rows that ``query`` locks (``... FOR UPDATE``) until the block ends."""
    holder = await asyncpg.connect(dsn)
    observer = await asyncpg.connect(dsn)
    try:
        async with holder.transaction():
            if not await holder.fetch(query, *args):
                raise AssertionError(f"no row to hold: {query}")
            yield RowQueue(holder.get_server_pid(), observer)
    finally:
        await observer.close()
        await holder.close()
