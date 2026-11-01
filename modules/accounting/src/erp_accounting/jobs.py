"""Period-housekeeping jobs (issue #59).

A ``@scheduled`` job fans out once per tenant through the worker
scheduler. The nightly run keeps fiscal periods in step with their years
(top-up any missing months — idempotent, never clobbering tenant edits)
and emits one ``accounting.period.closing_soon`` event per open period
ending within seven days, so tenants get a heads-up before the books
freeze. Events only: notifications are a separate module.
"""

from __future__ import annotations

import logging
from typing import Any, Final
from uuid import UUID

from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled
from erp_core.outbox import emit_event

from erp_accounting.service import generate_periods

logger = logging.getLogger(__name__)

#: Module-local registries: the decorators stamp specs here and
#: ``AccountingModule.register`` loads them into the composed registries
#: via ``ctx.jobs.load`` (worker startup composes onto the defaults).
jobs = JobRegistry()
schedules = ScheduleRegistry()

#: ``@scheduled`` job fanning out once per tenant.
PERIOD_JOB: Final[str] = "accounting.period_check"

#: Outbox event for one period ending within seven days.
PERIOD_EVENT: Final[str] = "accounting.period.closing_soon"

#: Five-field cron (pg_cron style): shortly after the nightly rebuild.
SCHEDULE_CRON: Final[str] = "0 5 * * *"

__all__ = [
    "PERIOD_EVENT",
    "PERIOD_JOB",
    "SCHEDULE_CRON",
    "jobs",
    "period_check",
    "schedules",
]


@scheduled(
    SCHEDULE_CRON,
    name=PERIOD_JOB,
    queue="default",
    timeout=300.0,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=jobs,
    schedule_registry=schedules,
)
async def period_check(ctx: Any) -> dict[str, Any]:
    """Top up missing periods and warn about periods ending within days.

    Tenant-scoped and idempotent: ``generate_periods`` skips months the
    tenant already has, and a period warns once per open row per run
    (the event carries the period id, so consumers dedupe). The job only
    stages outbox rows in its transaction — delivery belongs to the
    dispatcher, notification to a later module.
    """
    connection = ctx.connection
    tenant_id = UUID(str(ctx.tenant_id))
    years = await connection.fetch(
        "SELECT id FROM accounting.fiscal_year"
        " WHERE tenant_id = $1 AND deleted_at IS NULL AND NOT is_closed",
        tenant_id,
    )
    topped = 0
    for row in years:
        before = await connection.fetchval(
            "SELECT count(*) FROM accounting.fiscal_period"
            " WHERE tenant_id = $1 AND fiscal_year = $2 AND deleted_at IS NULL",
            tenant_id,
            UUID(str(row["id"])),
        )
        await generate_periods(connection, tenant_id=tenant_id, fiscal_year_id=UUID(str(row["id"])))
        after = await connection.fetchval(
            "SELECT count(*) FROM accounting.fiscal_period"
            " WHERE tenant_id = $1 AND fiscal_year = $2 AND deleted_at IS NULL",
            tenant_id,
            UUID(str(row["id"])),
        )
        topped += int(after) - int(before)
    closing = await connection.fetch(
        "SELECT id, period_name, end_date FROM accounting.fiscal_period"
        " WHERE tenant_id = $1 AND deleted_at IS NULL AND NOT is_closed"
        " AND end_date - CURRENT_DATE BETWEEN 0 AND 7",
        tenant_id,
    )
    warned = 0
    for row in closing:
        await emit_event(
            connection,
            tenant_id=tenant_id,
            event_type=PERIOD_EVENT,
            entity_key="accounting.FiscalPeriod",
            document_id=UUID(str(row["id"])),
            payload={"period": str(row["period_name"]), "end_date": str(row["end_date"])},
        )
        warned += 1
    logger.info(
        "period check topped up %d period(s), warned about %d closing period(s) for tenant %s",
        topped,
        warned,
        tenant_id,
    )
    return {"topped": topped, "warned": warned}
