"""Daily audit-log partition maintenance (issue #28, ARCHITECTURE.md §19).

A global ``@scheduled`` job: the scheduler fans it out once per active
tenant, but the work itself is tenant-independent and idempotent, so every
fan-out run converges on the same partitions. ``ensure_partitions(3)``
guarantees the current month plus three ahead exist; expired whole-month
partitions are detached and dropped only when ``AUDIT_RETENTION_MONTHS``
is set to a positive number (``0`` keeps everything forever).
"""

from __future__ import annotations

import logging
import os
from typing import Any

from erp_core.jobs import scheduled

from erp_worker.runner import HandlerContext

logger = logging.getLogger(__name__)

RETENTION_ENV_VAR = "AUDIT_RETENTION_MONTHS"
SCHEDULE_CRON = "0 3 * * *"
SCHEDULE_NAME = "audit.maintenance"
PARTITIONS_AHEAD = 3


def retention_months() -> int:
    """Retention window from the environment; ``0`` keeps forever."""
    try:
        return max(0, int(os.environ.get(RETENTION_ENV_VAR, "0").strip()))
    except ValueError:
        return 0


@scheduled(
    SCHEDULE_CRON,
    name=SCHEDULE_NAME,
    queue="default",
    timeout=600.0,
    retries=1,
)
async def audit_maintenance(ctx: HandlerContext) -> dict[str, Any]:
    """Ensure near-term partitions, then drop expired ones when configured."""
    created = await ctx.connection.fetchval("SELECT audit.ensure_partitions($1)", PARTITIONS_AHEAD)
    retention = retention_months()
    dropped: list[str] = []
    if retention > 0:
        dropped = list(
            await ctx.connection.fetchval("SELECT audit.drop_expired_partitions($1)", retention)
            or []
        )
    logger.info(
        "audit maintenance ensured %d partition(s), dropped %d (retention=%d)",
        len(created or []),
        len(dropped),
        retention,
    )
    return {"created": list(created or []), "dropped": dropped, "retention": retention}
