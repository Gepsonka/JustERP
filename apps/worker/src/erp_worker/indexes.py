"""Index maintenance (issue #173, ADR 0006).

:func:`run_forever_index_builder` builds the engine's own indexes that a module
upgrade left out because the table is large (issue #499).

The nightly job is about per-tenant custom-field indexes: it proposes candidates for
big tables (rows in ``core.custom_field_index_proposal`` for an admin to approve)
and drops engine-managed indexes whose tenant or field is gone. It never creates
one: that stays an explicit admin action through
:func:`erp_core.metadata.indexes.ensure_custom_field_index`.

The job's work is global, not per tenant — every scheduler fan-out converges on
the same proposals and orphans (like ``audit_maintenance``) — and runs on
its own short-lived connection as the worker component
(``erp_core.data.components``), which may reach the index registry; the
engine may not.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core.data import Component, acting_as
from erp_core.db import CheckedConnection
from erp_core.jobs import scheduled
from erp_core.metadata.index_builds import build_waiting_indexes
from erp_core.metadata.indexes import (
    PROPOSAL_ROW_THRESHOLD,
    drop_custom_field_index_if_unused,
    drop_orphan_custom_field_indexes,
    propose_custom_field_indexes,
)

from erp_worker.database import CONNECT_SECONDS, Database, Link, is_away
from erp_worker.runner import HandlerContext, RunnerSettings
from erp_worker.shutdown import first_of

logger = logging.getLogger(__name__)

THRESHOLD_ENV_VAR = "CUSTOM_FIELD_INDEX_ROW_THRESHOLD"
SCHEDULE_CRON = "0 4 * * *"
SCHEDULE_NAME = "core.custom_field_index_maintenance"
#: How often a worker looks whether an index is to be built.
BUILD_POLL_SECONDS: Final = 300.0


def proposal_row_threshold() -> int:
    """Estimated table rows above which the job proposes candidates."""
    try:
        return max(0, int(os.environ.get(THRESHOLD_ENV_VAR, "").strip() or PROPOSAL_ROW_THRESHOLD))
    except ValueError:
        return PROPOSAL_ROW_THRESHOLD


async def _worker_connection() -> asyncpg.Connection:
    """One short-lived worker-role connection for the privileged calls."""
    settings = RunnerSettings()
    return await asyncpg.connect(
        settings.database_url.get_secret_value(),
        timeout=CONNECT_SECONDS,
        connection_class=CheckedConnection,
    )


async def drop_index_of_deleted_field(table: str, field: str, tenant_id: UUID) -> str | None:
    """Drop a tenant's index on a custom field that is gone; the caller acts as the worker."""
    schema, _, name = table.partition(".")
    connection = await _worker_connection()
    try:
        return await drop_custom_field_index_if_unused(connection, schema, name, field, tenant_id)
    finally:
        await connection.close()


@scheduled(
    SCHEDULE_CRON,
    name=SCHEDULE_NAME,
    queue="default",
    timeout=600.0,
    retries=1,
)
async def custom_field_index_maintenance(ctx: HandlerContext) -> dict[str, Any]:
    """Propose custom-field index candidates, then drop orphaned indexes."""
    threshold = proposal_row_threshold()
    # The job runs in an engine transaction; index upkeep is the worker's own.
    with acting_as(Component.WORKER):
        connection = await _worker_connection()
        try:
            proposed = await propose_custom_field_indexes(connection, threshold)
            dropped = await drop_orphan_custom_field_indexes(connection)
        finally:
            await connection.close()
    logger.info(
        "custom-field index maintenance proposed %d candidate(s), dropped %d orphan(s)"
        " (threshold=%d) for tenant %s",
        proposed,
        len(dropped),
        threshold,
        ctx.tenant_id,
    )
    return {"proposed": proposed, "dropped": dropped, "threshold": threshold}


async def build_due_indexes(on_connected: Callable[[], None]) -> list[str]:
    """Build the indexes of large tables whose night has come; the caller acts as the worker."""
    connection = await _worker_connection()
    try:
        on_connected()
        return await build_waiting_indexes(connection)
    finally:
        await connection.close(timeout=CONNECT_SECONDS)


async def run_forever_index_builder(
    *,
    stop_event: asyncio.Event,
    poll_seconds: float = BUILD_POLL_SECONDS,
    database: Database | None = None,
) -> None:
    """Look for indexes to build until ``stop_event`` is set.

    A loop of its own and not a job: a build can wait an hour for an open
    transaction, which no queue should, and it belongs to no tenant.
    """
    link = (database or Database()).link("index builder", stop_event)
    while not stop_event.is_set():
        async with link.trying():
            await _build_until_stopped(link, stop_event)
        if link.is_lost:
            continue  # it has waited
        await first_of(stop_event.wait(), seconds=poll_seconds)


async def _build_until_stopped(link: Link, stop_event: asyncio.Event) -> None:
    # The database is reached before the build, which can take hours.
    build = asyncio.create_task(build_due_indexes(link.reached))
    try:
        await first_of(asyncio.wait([build]), stop_event.wait())
    finally:
        # Only a build in hand is left here. It goes back to the next worker.
        build.cancel()
        await asyncio.wait([build])
    if build.cancelled():
        return
    error = build.exception()
    if error is None:
        if build.result():
            logger.info("built index(es): %s", ", ".join(build.result()))
    elif is_away(error):
        raise error
    else:
        logger.error("could not look for indexes to build", exc_info=error)
