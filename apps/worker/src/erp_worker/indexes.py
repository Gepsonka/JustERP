"""Index maintenance (issue #173, ADR 0006).

Two nightly jobs. :func:`build_waiting_indexes` builds the engine's own indexes
that a module upgrade left out because the table is large (issue #499).

The other is about per-tenant custom-field indexes: it proposes candidates for
big tables (rows in ``core.custom_field_index_proposal`` for an admin to approve)
and drops engine-managed indexes whose tenant or field is gone. It never creates
one: that stays an explicit admin action through
:func:`erp_core.metadata.indexes.ensure_custom_field_index`.

The work is global, not per tenant — every scheduler fan-out converges on
the same proposals and orphans (like ``audit_maintenance``) — and runs on
its own short-lived connection as the worker component
(``erp_core.data.components``), which may reach the index registry; the
engine may not.
"""

from __future__ import annotations

import logging
import os
from typing import Any
from uuid import UUID

import asyncpg
from erp_core.data import Component, acting_as
from erp_core.db import CheckedConnection
from erp_core.jobs import scheduled
from erp_core.metadata.indexes import (
    PROPOSAL_ROW_THRESHOLD,
    build_waiting_indexes,
    drop_custom_field_index_if_unused,
    drop_orphan_custom_field_indexes,
    propose_custom_field_indexes,
)

from erp_worker.runner import DetachedContext, HandlerContext, RunnerSettings

logger = logging.getLogger(__name__)

THRESHOLD_ENV_VAR = "CUSTOM_FIELD_INDEX_ROW_THRESHOLD"
SCHEDULE_CRON = "0 4 * * *"
SCHEDULE_NAME = "core.custom_field_index_maintenance"
BUILD_CRON = "15 2 * * *"
BUILD_NAME = "core.build_waiting_indexes"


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
        settings.database_url.get_secret_value(), connection_class=CheckedConnection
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


@scheduled(
    BUILD_CRON, name=BUILD_NAME, queue="default", timeout=3600.0, retries=0, transaction=False
)
async def build_indexes(_ctx: DetachedContext) -> dict[str, Any]:
    """Build the engine's indexes that are missing or broken, while people go on writing.

    ``transaction=False``: a build waits for every open transaction, this job's own too.
    """
    with acting_as(Component.WORKER):
        connection = await _worker_connection()
        try:
            built = await build_waiting_indexes(connection)
        finally:
            await connection.close()
    if built:
        logger.info("built %d index(es): %s", len(built), ", ".join(built))
    return {"built": built}
