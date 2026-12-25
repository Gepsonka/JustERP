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
from erp_core.sdk import NOW, Table, raw_write, upsert_many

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

#: Open breaches, one row per (item, warehouse) of a tenant.
REORDER_STATE: Final = Table(
    "inventory.reorder_state",
    columns=("bin_qty", "reorder_level", "detected_at"),
    key=("item_id", "warehouse_id"),
)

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
    # One statement records every breach; only the new ones come back
    # (``DO NOTHING``), and only those emit.
    inserted = await upsert_many(
        connection,
        REORDER_STATE,
        [
            {
                "item_id": UUID(str(row["item_id"])),
                "warehouse_id": UUID(str(row["warehouse_id"])),
                "bin_qty": row["bin_qty"],
                "reorder_level": row["reorder_level"],
                "detected_at": NOW,
            }
            for row in breached
        ],
        conflict=("item_id", "warehouse_id"),
        update=None,
        tenant_id=tenant_id,
    )
    new_breaches = {(str(row["item_id"]), str(row["warehouse_id"])) for row in inserted}
    emitted = 0
    for row in breached:
        if (str(row["item_id"]), str(row["warehouse_id"])) not in new_breaches:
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
    # A purge with a sub-select (recovered or vanished bins): raw_write.
    rearmed_rows = await raw_write(
        connection,
        REORDER_STATE,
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
        " AND b.qty < i.reorder_level) RETURNING *",
        tenant_id,
        op="delete",
        pre_read={},
        tenant_id=tenant_id,
    )
    rearmed_count = len(rearmed_rows)
    logger.info(
        "reorder check emitted %d event(s), re-armed %d breach(es) for tenant %s",
        emitted,
        rearmed_count,
        tenant_id,
    )
    return {"emitted": emitted, "rearmed": rearmed_count}
