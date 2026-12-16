"""Nightly ledger balance rebuild (issue #46, ``ARCHITECTURE.md`` §20).

A global ``@scheduled`` job: the scheduler fans it out once per active
tenant, and the rebuild itself is tenant-scoped and idempotent — a second
run reports zero drift. Cached balances (``<table>_balance``) are derived
from entries, so the job converges every cache to exactly what the
entries say: missing rows are inserted, changed rows corrected, and cache
rows with no entries behind them removed. The job only ever writes
balance tables, never ledger rows (which the kernel's append-only
ledger rule guards on every write through the data layer, this job's
included).
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

from erp_core.jobs import scheduled
from erp_core.ledger import rebuild_balances

from erp_worker.runner import HandlerContext

logger = logging.getLogger(__name__)

SCHEDULE_CRON = "0 4 * * *"
SCHEDULE_NAME = "ledger.rebuild_balances"


@scheduled(
    SCHEDULE_CRON,
    name=SCHEDULE_NAME,
    queue="default",
    timeout=600.0,
    retries=1,
)
async def ledger_rebuild(ctx: HandlerContext, *, entity: str | None = None) -> dict[str, Any]:
    """Recompute one tenant's balance caches and report drift.

    ``entity`` optionally limits the run to a single ledger entity key
    (``t99.Flow``); without it every ledger entity rebuilds. Returns the
    per-entity drift (rows inserted, updated, deleted) so the nightly run
    is observable: any nonzero ``fixed`` count means the cache had
    drifted from its entries.
    """
    report = await rebuild_balances(ctx.connection, tenant_id=ctx.tenant_id, entity_key=entity)
    entities = []
    for item in report.entities:
        payload = dataclasses.asdict(item)
        payload["fixed"] = item.fixed
        entities.append(payload)
    result = {
        "entities": entities,
        "fixed": report.fixed,
    }
    logger.info(
        "ledger rebuild fixed %d cache row(s) across %d ledger(s) for tenant %s",
        report.fixed,
        len(report.entities),
        ctx.tenant_id,
    )
    return result
