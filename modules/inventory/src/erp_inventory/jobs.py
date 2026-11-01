"""Reorder check: one event per below-reorder breach (issue #50).

A ``@scheduled`` job (runs for every tenant through the worker
scheduler): bins below their item's reorder level emit
``inventory.stock.below_reorder`` through the outbox — once per
(item, warehouse) breach until the balance recovers above the level.
``inventory.reorder_state`` tracks open breaches, so re-runs stay quiet
(idempotent) and recovery re-arms the next breach. Events only:
notifications are a separate module.
"""

from __future__ import annotations

import logging
from typing import Any, Final
from uuid import UUID

from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled
from erp_core.outbox import emit_event

logger = logging.getLogger(__name__)

#: Module-local registries: the decorators stamp specs here and
#: ``InventoryModule.register`` loads them into the composed registries
#: via ``ctx.jobs.load`` (worker startup composes onto the defaults).
jobs = JobRegistry()
schedules = ScheduleRegistry()

#: ``@scheduled`` job fanning out once per tenant.
REORDER_JOB: Final[str] = "inventory.reorder_check"

#: Outbox event for one open breach (consumed by notifications later).
REORDER_EVENT: Final[str] = "inventory.stock.below_reorder"

#: Five-field cron (pg_cron style): shortly after the nightly rebuild.
SCHEDULE_CRON: Final[str] = "0 5 * * *"

__all__ = [
    "REORDER_EVENT",
    "REORDER_JOB",
    "SCHEDULE_CRON",
    "jobs",
    "reorder_check",
    "schedules",
]


@scheduled(
    SCHEDULE_CRON,
    name=REORDER_JOB,
    queue="default",
    timeout=300.0,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=jobs,
    schedule_registry=schedules,
)
async def reorder_check(ctx: Any) -> dict[str, Any]:
    """Emit one event per newly breached bin, re-arm recovered ones.

    Tenant-scoped and idempotent: a breach already recorded in
    ``inventory.reorder_state`` emits nothing, and state rows whose bin
    recovered (or whose masters are gone/disabled) are deleted so the
    next breach emits again. The job only stages outbox rows in its
    transaction — delivery belongs to the dispatcher, notification to a
    later module.
    """
    connection = ctx.connection
    tenant_id = UUID(str(ctx.tenant_id))
    breached = await connection.fetch(
        "SELECT b.id AS bin_id, b.warehouse AS warehouse_id, b.item AS item_id,"
        " b.qty AS bin_qty, i.reorder_level AS reorder_level"
        " FROM inventory.stock_ledger_entry_balance b"
        " JOIN inventory.item i ON i.id = b.item"
        " AND i.tenant_id = b.tenant_id AND i.deleted_at IS NULL"
        " JOIN inventory.warehouse w ON w.id = b.warehouse"
        " AND w.tenant_id = b.tenant_id AND w.deleted_at IS NULL"
        " WHERE b.tenant_id = $1 AND b.deleted_at IS NULL"
        " AND i.reorder_level IS NOT NULL"
        " AND NOT i.disabled AND NOT w.disabled"
        " AND b.qty < i.reorder_level",
        tenant_id,
    )
    emitted = 0
    for row in breached:
        inserted = await connection.fetchval(
            "INSERT INTO inventory.reorder_state"
            " (tenant_id, item_id, warehouse_id, bin_qty, reorder_level)"
            " VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING RETURNING 1",
            tenant_id,
            UUID(str(row["item_id"])),
            UUID(str(row["warehouse_id"])),
            row["bin_qty"],
            row["reorder_level"],
        )
        if inserted is None:
            continue
        await emit_event(
            connection,
            tenant_id=tenant_id,
            event_type=REORDER_EVENT,
            entity_key="inventory.Bin",
            document_id=UUID(str(row["bin_id"])),
            payload={
                "item": str(row["item_id"]),
                "warehouse": str(row["warehouse_id"]),
                "qty": str(row["bin_qty"]),
                "reorder_level": str(row["reorder_level"]),
            },
        )
        emitted += 1
    rearmed_rows = await connection.fetch(
        "DELETE FROM inventory.reorder_state s WHERE s.tenant_id = $1 AND NOT EXISTS ("
        " SELECT 1 FROM inventory.stock_ledger_entry_balance b"
        " JOIN inventory.item i ON i.id = b.item"
        " AND i.tenant_id = b.tenant_id AND i.deleted_at IS NULL"
        " JOIN inventory.warehouse w ON w.id = b.warehouse"
        " AND w.tenant_id = b.tenant_id AND w.deleted_at IS NULL"
        " WHERE b.tenant_id = s.tenant_id AND b.item = s.item_id"
        " AND b.warehouse = s.warehouse_id AND b.deleted_at IS NULL"
        " AND i.reorder_level IS NOT NULL"
        " AND NOT i.disabled AND NOT w.disabled"
        " AND b.qty < i.reorder_level) RETURNING 1",
        tenant_id,
    )
    rearmed_count = len(rearmed_rows)
    logger.info(
        "reorder check emitted %d event(s), re-armed %d breach(es) for tenant %s",
        emitted,
        rearmed_count,
        tenant_id,
    )
    return {"emitted": emitted, "rearmed": rearmed_count}
