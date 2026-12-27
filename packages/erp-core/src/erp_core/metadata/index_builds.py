"""The worker's builds of indexes on large tables (issue #499, ADR 0006).

``CREATE INDEX`` in the metadata sync would stop every save on the table until
the sync ends. So for a large table the sync only registers the index, with the
night from which it may be built (``core.managed_index.build_after``), and
:func:`build_waiting_indexes` builds it with ``CREATE INDEX CONCURRENTLY``.

One index is built at a time in the whole installation: two builds on one table
wait for each other, and Postgres ends one of them. A run therefore claims an
index in its registry row, and no other run starts while a claim holds. A claim
is never renewed, because Postgres itself ends the build before the claim does
(``statement_timeout``), even if the worker is gone. Nor does a run start while
Postgres builds any other index, such as one an operator makes by hand.

A build that fails costs its time again only after two nights, then after four,
eight and so on. The log and ``build_error`` say why.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import asyncpg

from erp_core.data.writes import update
from erp_core.error_text import error_text
from erp_core.metadata.indexes import (
    MANAGED_INDEX,
    ColumnIndex,
    IndexManagementError,
    TableBusyError,
    build_night,
    index_is_usable,
    indexes_with_keys,
    list_index_name,
    one_index_request,
    other_keys_message,
)

__all__ = ["BUILD_SECONDS", "build_waiting_indexes"]

logger = logging.getLogger(__name__)

#: How long one statement of a build may take: dropping what a stopped build
#: left, and the build. It includes the wait for every transaction that is open.
BUILD_SECONDS: Final = 3600.0

#: The longest pause after a failed build.
_MOST_NIGHTS: Final = 32


@dataclass(frozen=True, slots=True)
class _Claim:
    index: ColumnIndex
    #: How often it was tried, this time included.
    attempts: int
    #: When it is tried again if it fails.
    next_try: datetime


async def build_waiting_indexes(
    conn: Any, *, at_once: bool = False, seconds: float = BUILD_SECONDS
) -> list[str]:
    """Build the registered indexes whose night has come; returns the names of those built.

    ``at_once`` takes those of later nights too. ``conn`` must be a connection of
    its own, without a transaction. Does nothing while another run builds. What
    fails is reported and left for a later night.
    """
    if conn.is_in_transaction():
        raise IndexManagementError("building indexes needs a connection without a transaction")
    built: list[str] = []
    tried: list[str] = []
    before = await conn.fetchval("SELECT current_setting('statement_timeout')")
    while (claim := await _claim(conn, tried, at_once=at_once, seconds=seconds)) is not None:
        name = claim.index.qualified
        tried.append(name)
        try:
            await conn.execute(f"SET statement_timeout = {int(seconds * 1000)}")
            try:
                await _build(conn, claim.index)
            finally:
                await conn.execute("SELECT set_config('statement_timeout', $1, false)", before)
            if await _finish(conn, claim.index):
                built.append(name)
        except asyncio.CancelledError:
            # The worker stops: not the build's fault, so the next worker goes on.
            await _settle(
                conn, name, build_after=datetime.now(UTC), build_attempts=claim.attempts - 1
            )
            raise
        except (IndexManagementError, asyncpg.PostgresError) as exc:
            await _report(conn, claim, exc, seconds)
    return built


async def _claim(conn: Any, tried: list[str], *, at_once: bool, seconds: float) -> _Claim | None:
    """Take the next index to build, unless another run has one."""
    try:
        async with one_index_request(conn):
            if await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM core.managed_index m"
                " WHERE m.kind = 'field' AND m.build_claimed_until > clock_timestamp())"
                " OR EXISTS (SELECT 1 FROM pg_stat_progress_create_index p"
                " WHERE p.datname = current_database())"
            ):
                logger.info("another run builds an index")
                return None
            row = await conn.fetchrow(
                "SELECT m.index_name, m.short_name, m.schema_name, m.table_name, m.column_name,"
                " m.build_attempts, clock_timestamp() AS now FROM core.managed_index m"
                " WHERE m.kind = 'field' AND (m.build_after <= clock_timestamp()"
                " OR ($1 AND m.build_after IS NOT NULL)) AND m.index_name <> ALL($2::text[])"
                " AND to_regclass(m.schema_name || '.' || m.table_name) IS NOT NULL"
                " ORDER BY m.build_after, m.index_name LIMIT 1",
                at_once,
                tried,
            )
            if row is None:
                return None
            # The clock that the claim is compared with, not the worker's.
            now = row["now"]
            attempts = row["build_attempts"] + 1
            claim = _Claim(
                index=ColumnIndex(
                    row["schema_name"],
                    row["table_name"],
                    row["column_name"],
                    newest_first=row["short_name"]
                    == list_index_name(row["table_name"], row["column_name"]),
                ),
                attempts=attempts,
                next_try=build_night(now, min(2**attempts, _MOST_NIGHTS)),
            )
            # Now, so that a build that takes the worker down with it waits as well.
            await update(
                conn,
                MANAGED_INDEX,
                row["index_name"],
                {
                    "build_attempts": attempts,
                    "build_after": claim.next_try,
                    # Two statements at most, and some time to write down the result.
                    "build_claimed_until": now + timedelta(seconds=2 * seconds + 300),
                },
            )
            return claim
    except TableBusyError:
        logger.info("another index request is running")
        return None


async def _build(conn: Any, index: ColumnIndex) -> None:
    """Make the index if it isn't there. Nobody's save waits for this."""
    usable = await index_is_usable(conn, index.qualified)
    if usable:
        if index.name not in await indexes_with_keys(conn, index):
            raise IndexManagementError(other_keys_message(index))
        return  # finished without the worker that began it
    if usable is not None:
        await _drop(conn, index)
    await conn.execute(f'CREATE INDEX CONCURRENTLY "{index.name}" ON {index.definition}')


async def _drop(conn: Any, index: ColumnIndex) -> None:
    await conn.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{index.schema}"."{index.name}"')


async def _finish(conn: Any, index: ColumnIndex) -> bool:
    if await _settle(conn, index.qualified, build_after=None, build_attempts=0):
        return True
    # An upgrade that no longer wants the index was faster than the build.
    await _drop(conn, index)
    return False


async def _settle(conn: Any, name: str, *, build_error: str | None = None, **values: Any) -> bool:
    """End the claim and write down the result; False if the index is no longer registered."""
    row = await update(
        conn,
        MANAGED_INDEX,
        name,
        {"build_claimed_until": None, "build_error": build_error, **values},
    )
    return row is not None


async def _report(conn: Any, claim: _Claim, exc: Exception, seconds: float) -> None:
    reason = (
        f"not finished after {seconds:g} s: a transaction was open all the time,"
        " or the table needs longer"
        if isinstance(exc, asyncpg.QueryCanceledError)
        else error_text(exc)
    )
    logger.error(
        "index %s was not built (try %d): %s. The next try is after %s",
        claim.index.qualified,
        claim.attempts,
        reason,
        claim.next_try,
    )
    await _settle(conn, claim.index.qualified, build_error=reason)
