"""Worker job: delete the files of transfers that expired (issue #512)."""

from __future__ import annotations

import logging
from typing import Any, Final
from uuid import UUID

from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled

from erp_import_export import tables

__all__ = ["delete_expired_files"]

logger = logging.getLogger(__name__)

# Own registries: registering the module is what puts the job on the shared ones.
_jobs: Final = JobRegistry()
_schedules: Final = ScheduleRegistry()


@scheduled(
    "20 * * * *",
    name="import_export.delete_expired_files",
    queue="default",
    timeout=300.0,
    retries=1,
    while_suspended=True,
    registry=_jobs,
    schedule_registry=_schedules,
)
async def delete_expired_files(ctx: Any) -> None:
    """Empty the tenant's transfers whose time is over: uploads and results.

    The files are on the rows, so the run that fails changes nothing and the
    next one deletes them.
    """
    tenant_id = UUID(str(ctx.tenant_id))
    count = await tables.forget_jobs(ctx.connection, tenant_id=tenant_id, overdue_only=True)
    if count:
        logger.info("deleted the files of %d expired transfer(s) of tenant %s", count, tenant_id)
