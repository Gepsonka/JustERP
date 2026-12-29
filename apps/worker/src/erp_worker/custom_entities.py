"""Keeps the typed copies of records made in the app right (ADR 0016).

- **Fill:** when an entity in use gets another copy, its records are gone through in
  portions, each in its own transaction, so no write waits long. After
  :data:`PORTIONS_PER_RUN` the job makes room for others and sends itself again.
  Lists use the copy when all of it is there.
- **Every night** the copies are compared with the records. A difference is logged
  and repaired, and a fill whose job is gone starts again. ``erp records check``
  does the same on request.
"""

from __future__ import annotations

import logging
from typing import Any, Final
from uuid import UUID

from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.upkeep import (
    FILL_JOB,
    find_differences,
    finish_fill,
    queue_fill,
    refill_portion,
)
from erp_core.jobs import job, scheduled

from erp_worker.runner import DetachedContext, HandlerContext

logger = logging.getLogger(__name__)

PORTIONS_PER_RUN: Final = 20

CHECK_CRON: Final = "50 2 * * *"
CHECK_SCHEDULE: Final = "core.check_record_copies"


@job(name=FILL_JOB, timeout=600.0, retries=5, transaction=False)
async def fill_record_copies(ctx: DetachedContext, entity_id: str, after: str) -> None:
    """Fill the copies of an entity's records behind ``after`` and take them into use."""
    entity, position = UUID(entity_id), UUID(after)
    for _ in range(PORTIONS_PER_RUN):
        async with ctx.transaction() as tx:
            portion = await refill_portion(
                tx.connection, tenant_id=ctx.tenant_id, entity_id=entity, after=position
            )
        for same in portion.duplicates:
            logger.error(
                "%s %s has a %s that another record has too", same.entity, same.record, same.field
            )
        if portion.last is None:
            async with ctx.transaction() as tx:
                without = await finish_fill(
                    tx.connection, tenant_id=ctx.tenant_id, entity_id=entity
                )
            if without:
                logger.warning("no copies yet of %s: a value does not fit", ", ".join(without))
            return
        position = portion.last
    async with ctx.transaction() as tx:
        await queue_fill(tx.connection, tenant_id=ctx.tenant_id, entity_id=entity, after=position)


@scheduled(CHECK_CRON, name=CHECK_SCHEDULE, queue="default", timeout=600.0, retries=1)
async def check_record_copies(ctx: HandlerContext) -> dict[str, Any]:
    """Compare the copies of one tenant with its records and have the wrong ones filled."""
    differences = await find_differences(ctx.connection, tenant_id=ctx.tenant_id)
    for found in differences:
        logger.error(
            "%d records of %s have another %s in the list than in the record",
            found.records,
            found.entity,
            found.field or f"{found.column}, which no field has,",
        )
    wrong = {found.entity for found in differences}
    entities = await applied_entities(ctx.connection, tenant_id=ctx.tenant_id)
    to_fill = [
        entity
        for entity in entities.values()
        if entity.key in wrong or not all(copy.is_complete for copy in entity.copies)
    ]
    for entity in to_fill:
        await queue_fill(ctx.connection, tenant_id=ctx.tenant_id, entity_id=entity.id)
    return {
        "different": [f"{found.entity}.{found.field or found.column}" for found in differences],
        "filling": [entity.key for entity in to_fill],
    }
