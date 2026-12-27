"""What follows the deletion of a tenant's custom field (issue #482).

Both jobs are sent by :mod:`erp_core.metadata.custom_fields`, in the
transaction of the request that asked for them:

- the field's index is dropped at once. Until the nightly clean-up comes by
  (:mod:`erp_worker.indexes`) it would cost every tenant's writes for nothing.
  A table that stays busy is tried again, and the clean-up is the safety net;
- the values are cleared in portions, each in its own transaction, so no other
  write waits long. After :data:`PORTIONS_PER_RUN` the job makes room for the
  others in the queue and sends itself again. A retry after a failure goes on
  where the message says and finds nothing left to do in the part that is done.

A clearing whose job failed too often is sent again every night.
"""

from __future__ import annotations

import logging
from typing import Final
from uuid import UUID

from erp_core.data import Component, acting_as
from erp_core.jobs import job, scheduled
from erp_core.kernel.audit import audit_actor
from erp_core.metadata.custom_fields import (
    CLEAR_VALUES_JOB,
    DROP_INDEX_JOB,
    clear_portion,
    continue_clearing,
    restart_clearings,
)

from erp_worker.indexes import drop_index_of_deleted_field
from erp_worker.runner import DetachedContext, HandlerContext

logger = logging.getLogger(__name__)

PORTIONS_PER_RUN: Final = 20
#: Seconds before a pass that starts over, for the records that were in use.
RETRY_DELAY: Final = 30

RESTART_CRON: Final = "30 3 * * *"
RESTART_SCHEDULE: Final = "core.restart_custom_field_clearings"


@job(name=DROP_INDEX_JOB, timeout=60.0, retries=5, base_delay_seconds=10.0, transaction=False)
async def drop_custom_field_index(ctx: DetachedContext, entity_key: str, name: str) -> None:
    """Drop the index of a custom field the tenant deleted, if it had one."""
    async with ctx.transaction() as tx:
        table = await tx.connection.fetchval(
            "SELECT table_name FROM meta.entity WHERE key = $1", entity_key
        )
    if table is None:
        return
    with acting_as(Component.WORKER):
        dropped = await drop_index_of_deleted_field(str(table), name, ctx.tenant_id)
    if dropped is not None:
        logger.info("dropped index %s of the deleted custom field %s", dropped, name)


@job(name=CLEAR_VALUES_JOB, timeout=600.0, retries=5, transaction=False)
async def clear_custom_field_values(
    ctx: DetachedContext, entity_key: str, name: str, after: str, actor: str | None = None
) -> None:
    """Clear the values of a deleted custom field, from the record after ``after`` on."""
    position = UUID(after)
    for _ in range(PORTIONS_PER_RUN):
        async with ctx.transaction() as tx:
            with audit_actor(actor):
                following = await clear_portion(
                    tx.connection,
                    tenant_id=ctx.tenant_id,
                    entity_key=entity_key,
                    name=name,
                    after=position,
                )
        if following is None:
            logger.info("cleared the values of the deleted custom field %s", name)
            return
        starts_over = following < position
        position = following
        if starts_over:
            break
    async with ctx.transaction() as tx:
        await continue_clearing(
            tx.connection,
            tenant_id=ctx.tenant_id,
            entity_key=entity_key,
            name=name,
            actor=None if actor is None else UUID(actor),
            after=position,
            delay=RETRY_DELAY if starts_over else 0,
        )


@scheduled(RESTART_CRON, name=RESTART_SCHEDULE, queue="default", timeout=60.0, retries=1)
async def restart_lost_clearings(ctx: HandlerContext) -> dict[str, list[str]]:
    """Go on with the tenant's clearings whose job is gone."""
    with acting_as(Component.WORKER):
        restarted = await restart_clearings(ctx.connection, tenant_id=ctx.tenant_id)
    for name in restarted:
        logger.warning("clearing the old values of %s had stopped; it goes on", name)
    return {"restarted": restarted}
