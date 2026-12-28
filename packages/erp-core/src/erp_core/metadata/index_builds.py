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

A connection that dies without a word is cut when the claim ends, so that the run
does not wait for ever. The database going away raises here, and the build then
counts as a failed one: perhaps the build is what took the database down.

A build that fails costs its time again only after two nights, then after four,
eight and so on. The log and ``build_error`` say why. The broken index it leaves
would cost every save until then, so it goes in the next night (``drop_after``).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

import asyncpg

from erp_core.data.writes import NOW, update
from erp_core.db import cut_after
from erp_core.error_text import error_text
from erp_core.metadata.indexes import (
    MANAGED_INDEX,
    ColumnIndex,
    IndexManagementError,
    TableBusyError,
    build_night,
    column_index_is_usable,
    list_index_name,
    one_index_request,
)

__all__ = ["BUILD_SECONDS", "build_waiting_indexes"]

logger = logging.getLogger(__name__)

#: How long one statement of a build may take: dropping what a stopped build
#: left, and the build. It includes the wait for every transaction that is open.
BUILD_SECONDS: Final = 3600.0

#: What a claim holds beyond its two statements, to write down the result.
_SETTLE_SECONDS: Final = 300.0

#: The longest pause after a failed build.
_MOST_NIGHTS: Final = 32


@dataclass(frozen=True, slots=True)
class _Claim:
    index: ColumnIndex
    #: False: the build's night has not come, only what a failed one left is to go.
    builds: bool
    #: How often a build was tried, this time included.
    attempts: int
    #: When it is tried again if it fails.
    next_try: datetime


async def build_waiting_indexes(
    conn: Any, *, at_once: bool = False, seconds: float = BUILD_SECONDS
) -> list[str]:
    """Build the registered indexes whose night has come; returns the names of those built.

    Before that it drops what failed builds left of indexes with a later night.
    ``at_once`` takes those of later nights too. ``conn`` must be a connection of
    its own, without a transaction. Does nothing while another run builds. What
    fails is reported and left for a later night.
    """
    if conn.is_in_transaction():
        raise IndexManagementError("building indexes needs a connection without a transaction")
    built: list[str] = []
    tried: list[str] = []
    before = await conn.fetchval("SELECT current_setting('statement_timeout')")
    while True:
        with cut_after(conn, _claim_seconds(seconds)):
            claim = await _claim(conn, tried, at_once=at_once, seconds=seconds)
            if claim is None:
                return built
            tried.append(claim.index.qualified)
            if await _carry_out(conn, claim, seconds=seconds, usual_timeout=before):
                built.append(claim.index.qualified)


def _claim_seconds(seconds: float) -> float:
    """How long a claim holds: two statements at most, and some time to write down the result."""
    return 2 * seconds + _SETTLE_SECONDS


async def _carry_out(conn: Any, claim: _Claim, *, seconds: float, usual_timeout: str) -> bool:
    """Build or drop what was claimed and end the claim; whether an index was built."""
    name = claim.index.qualified
    try:
        await conn.execute(f"SET statement_timeout = {int(seconds * 1000)}")
        try:
            await (_build if claim.builds else _drop)(conn, claim.index)
        finally:
            await conn.execute("SELECT set_config('statement_timeout', $1, false)", usual_timeout)
        if claim.builds:
            return await _finish(conn, claim.index)
        await _settle(conn, name, drop_after=None)
    except asyncio.CancelledError:
        # The worker stops: not the build's fault, so the next worker goes on.
        if claim.builds:
            await _settle(conn, name, build_after=NOW, build_attempts=claim.attempts - 1)
        else:
            await _settle(conn, name, drop_after=NOW)
        raise
    except (IndexManagementError, asyncpg.PostgresError) as exc:
        await _report(conn, claim, exc, seconds)
    return False


async def _claim(conn: Any, tried: list[str], *, at_once: bool, seconds: float) -> _Claim | None:
    """Take the next index to build or to drop, unless another run has one."""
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
                " m.build_attempts, due.builds, clock_timestamp() AS now"
                " FROM core.managed_index m CROSS JOIN LATERAL"
                " (SELECT $1 OR m.build_after <= clock_timestamp() AS builds) due"
                " WHERE m.kind = 'field' AND m.build_after IS NOT NULL"
                " AND (due.builds OR (m.drop_after <= clock_timestamp()"
                " AND EXISTS (SELECT 1 FROM pg_index i WHERE NOT i.indisvalid"
                " AND i.indexrelid = to_regclass(m.index_name))))"
                " AND m.index_name <> ALL($2::text[])"
                " AND to_regclass(m.schema_name || '.' || m.table_name) IS NOT NULL"
                " ORDER BY due.builds, m.build_after, m.index_name LIMIT 1",
                at_once,
                tried,
            )
            if row is None:
                return None
            # The clock that the claim is compared with, not the worker's.
            now = row["now"]
            builds = row["builds"]
            attempts = row["build_attempts"] + (1 if builds else 0)
            tomorrow = build_night(now)
            claim = _Claim(
                index=ColumnIndex(
                    row["schema_name"],
                    row["table_name"],
                    row["column_name"],
                    newest_first=row["short_name"]
                    == list_index_name(row["table_name"], row["column_name"]),
                ),
                builds=builds,
                attempts=attempts,
                next_try=build_night(now, min(2**attempts, _MOST_NIGHTS)) if builds else tomorrow,
            )
            # Now, so that a build that takes the worker down with it waits as well.
            await update(
                conn,
                MANAGED_INDEX,
                row["index_name"],
                {
                    "build_attempts": attempts,
                    **({"build_after": claim.next_try} if builds else {}),
                    "drop_after": tomorrow,
                    "build_claimed_until": now + timedelta(seconds=_claim_seconds(seconds)),
                },
            )
            return claim
    except TableBusyError:
        logger.info("another index request is running")
        return None


async def _build(conn: Any, index: ColumnIndex) -> None:
    """Make the index if it isn't there. Nobody's save waits for this."""
    usable = await column_index_is_usable(conn, index)
    if usable:
        return  # finished without the worker that began it
    if usable is not None:
        await _drop(conn, index)
    await conn.execute(f'CREATE INDEX CONCURRENTLY "{index.name}" ON {index.definition}')


async def _drop(conn: Any, index: ColumnIndex) -> None:
    await conn.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{index.schema}"."{index.name}"')


async def _finish(conn: Any, index: ColumnIndex) -> bool:
    done = {"build_after": None, "build_attempts": 0, "build_error": None, "drop_after": None}
    if await _settle(conn, index.qualified, **done):
        return True
    # An upgrade that no longer wants the index was faster than the build.
    await _drop(conn, index)
    return False


async def _settle(conn: Any, name: str, **values: Any) -> bool:
    """End the claim and write down the result; False if the index is no longer registered."""
    row = await update(conn, MANAGED_INDEX, name, {"build_claimed_until": None, **values})
    return row is not None


async def _report(conn: Any, claim: _Claim, exc: Exception, seconds: float) -> None:
    reason = (
        f"not finished after {seconds:g} s: a transaction was open all the time,"
        " or the table needs longer"
        if isinstance(exc, asyncpg.QueryCanceledError)
        else error_text(exc)
    )
    if not claim.builds:
        logger.error(
            "what a failed build left of index %s was not dropped: %s. The next try is after %s",
            claim.index.qualified,
            reason,
            claim.next_try,
        )
        await _settle(conn, claim.index.qualified)  # build_error stays: why it was not built
        return
    logger.error(
        "index %s was not built (try %d): %s. The next try is after %s",
        claim.index.qualified,
        claim.attempts,
        reason,
        claim.next_try,
    )
    await _settle(conn, claim.index.qualified, build_error=reason)
