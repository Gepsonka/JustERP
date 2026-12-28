"""Riding out a database that is away (issue #487).

A restart of Postgres, a broken network or a server with no connection to spare
ends no loop of the worker. The loop waits, longer each time, and goes on where
it was. The first loop to notice says so in the log, and the last one to get
through says that it is over: once each, however long it takes. In between, each
further kind of reason is logged once: a password that was changed shows only
when a loop connects again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Iterator
from typing import Final

import asyncpg
from erp_core.db import CheckedConnection
from erp_core.error_text import error_text

from erp_worker.shutdown import first_of

__all__ = [
    "CONNECT_SECONDS",
    "Database",
    "DatabaseAwayError",
    "Link",
    "is_away",
    "is_closed",
    "open_pool",
    "pauses",
    "was_cut_off",
]

logger = logging.getLogger(__name__)

#: How long to wait before each new try; the last one repeats.
_PAUSES: Final = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
#: How long a loop waits for a connection.
CONNECT_SECONDS: Final = 15.0
#: How long the connections of a pool may take to say goodbye.
_CLOSE_SECONDS: Final = 5.0

#: What Postgres, or a pooler before it, says when it takes nobody or sends
#: everybody away. None of these is about the statement. After a failover the
#: address may lead to a server that only reads, and while a password is changed
#: the worker may still have the old one.
_SENT_AWAY: Final = (
    asyncpg.PostgresConnectionError,
    asyncpg.AdminShutdownError,
    asyncpg.CrashShutdownError,
    asyncpg.CannotConnectNowError,
    asyncpg.IdleInTransactionSessionTimeoutError,
    asyncpg.InvalidAuthorizationSpecificationError,  # a refused password as well
    asyncpg.ReadOnlySQLTransactionError,
    asyncpg.TooManyConnectionsError,
)


class DatabaseAwayError(ConnectionError):
    """The database went away under a job or handler: that was no failed attempt."""


def was_cut_off(exc: BaseException | None) -> bool:
    """Whether ``exc``, or what led to it, is a database connection that was refused or lost."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, (DatabaseAwayError, *_SENT_AWAY)):
            return True
        # asyncpg has one class for this and for its wrong use.
        if isinstance(exc, asyncpg.InterfaceError) and (
            "connection is closed" in str(exc) or "back to the pool" in str(exc)
        ):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def is_away(exc: BaseException) -> bool:
    """Whether a step that talks to nobody but the database failed because that is away.

    Such a step has no other reason for an ``OSError``: a refused connection, a
    name that is not found, or a wait that took too long.
    """
    return isinstance(exc, OSError) or was_cut_off(exc)


def is_closed(connection: asyncpg.Connection) -> bool:
    """Whether ``connection``, taken from a pool and not given back, has ended."""
    try:
        return bool(connection.is_closed())
    except asyncpg.InterfaceError:  # the pool has taken the broken one back
        return True


def pauses() -> Iterator[float]:
    """The growing pauses between tries, without end."""
    yield from _PAUSES
    while True:
        yield _PAUSES[-1]


@contextlib.asynccontextmanager
async def open_pool(dsn: str, *, max_size: int) -> AsyncIterator[asyncpg.Pool]:
    """A pool that connects when it is first used, so it can be opened during an outage.

    It gives out no connection to a standby.
    """
    pool = await asyncpg.create_pool(
        dsn,
        min_size=0,
        max_size=max_size,
        # Same pooler note as the engine (ARCHITECTURE.md §6.6).
        statement_cache_size=0,
        connection_class=CheckedConnection,
        setup=_refuse_a_standby,
    )
    try:
        yield pool
    finally:
        with contextlib.suppress(TimeoutError):  # it cuts them when interrupted
            async with asyncio.timeout(_CLOSE_SECONDS):
                await pool.close()


async def _refuse_a_standby(connection: asyncpg.pool.PoolConnectionProxy) -> None:
    """Fail on a connection to a server that only reads, which makes the pool close it.

    It would last, although the address leads to the new primary by now.
    """
    if getattr(connection.get_settings(), "in_hot_standby", "off") == "on":
        raise asyncpg.ReadOnlySQLTransactionError("the database is a standby")


class Database:
    """Whether the loops of this worker reach their database."""

    def __init__(self) -> None:
        self._links: list[Link] = []
        self._away_since: float | None = None
        #: The kinds of errors that this outage has shown, all of them logged.
        self._reasons: set[type[BaseException]] = set()

    def link(self, name: str, stop_event: asyncio.Event) -> Link:
        """The connection of one more loop, which has yet to reach the database."""
        link = Link(self, name, stop_event)
        self._links.append(link)
        return link

    @property
    def is_reached(self) -> bool:
        """Whether every loop got through the last time it tried."""
        return bool(self._links) and all(link.is_reached for link in self._links)

    @property
    def why_not_reached(self) -> str:
        """Which loops did not get through, and what each was told; empty when all did."""
        if not self._links:
            return "no loop has started yet"
        return "; ".join(
            f"{link.name}: {link.problem}" for link in self._links if not link.is_reached
        )

    def note(self, link: Link, exc: BaseException | None) -> None:
        """Log when the database goes away, each new reason, and when it is back for all loops."""
        if exc is not None:
            if self._away_since is None:
                self._away_since = time.monotonic()
                logger.warning(
                    "the database is away, says the %s (%s); the worker waits for it",
                    link.name,
                    error_text(exc),
                )
            elif type(exc) not in self._reasons:
                logger.warning(
                    "the database is still away, says the %s (%s)", link.name, error_text(exc)
                )
            self._reasons.add(type(exc))
        elif self._away_since is not None and not any(each.is_lost for each in self._links):
            logger.warning("the database is back after %.0fs", time.monotonic() - self._away_since)
            self._away_since = None
            self._reasons.clear()


class Link:
    """One loop and its database: what the last try said, and when to try again."""

    def __init__(self, database: Database, name: str, stop_event: asyncio.Event) -> None:
        self.name = name
        self.is_reached = False
        self.is_lost = False
        #: What stands between this loop and the database, for the log.
        self.problem = "has not asked the database yet"
        self._database = database
        self._stop_event = stop_event
        self._pauses = pauses()
        self._again_at = 0.0

    @property
    def stops(self) -> bool:
        """Whether the worker stops."""
        return self._stop_event.is_set()

    def reached(self) -> None:
        """The database answered."""
        self.is_reached = True
        if self.is_lost:
            self.is_lost = False
            self._pauses = pauses()
            self._database.note(self, None)

    def lost(self, exc: BaseException) -> None:
        """It did not, because of ``exc``: the next try has to :meth:`wait`."""
        self.is_reached = False
        self.is_lost = True
        self.problem = error_text(exc)
        self._again_at = time.monotonic() + next(self._pauses)
        self._database.note(self, exc)

    async def wait(self) -> None:
        """Sit out the pause after a loss, or until the worker stops."""
        left = self._again_at - time.monotonic()
        if self.is_lost and left > 0:
            await first_of(self._stop_event.wait(), seconds=left)

    @contextlib.asynccontextmanager
    async def trying(self) -> AsyncIterator[None]:
        """Run a block that needs the database; when that is away, end it and wait.

        Every other error goes through.
        """
        try:
            yield
        except Exception as exc:
            if not is_away(exc):
                raise
            self.lost(exc)
            await self.wait()
        else:
            self.reached()
