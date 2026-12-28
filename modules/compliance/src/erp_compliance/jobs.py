"""Retention worker job: delete expired export files on schedule (issue #71).

``compliance.purge_expired`` fans out once per tenant through the worker
scheduler (daily): finished exports past their retention window lose
their S3 objects and read as ``expired``, and preview runs past their
TTL cancel so a stale confirmation can never execute. The job is
idempotent (re-running finds nothing) and best-effort on storage (a
missing object is already gone).

``compliance.erase_kept_records`` finishes anonymizations: records that a run had
to keep as they were issued, such as invoices, lose the personal data on the day
after their time is over (issue #527).
"""

from __future__ import annotations

import logging
from typing import Any, Final
from uuid import UUID

from erp_core.controllers import ControllerRegistry
from erp_core.db import EngineTransaction
from erp_core.hooks import HookRegistry
from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled
from erp_core.sdk import EngineHandle, EngineRegistries
from erp_core.services import get_service_registry
from erp_core.storage import get_s3_client, s3_settings_from_env

from erp_compliance import anonymize, common, kept
from erp_compliance import tables as compliance_tables

__all__ = ["ERASE_JOB", "PURGE_JOB", "erase_kept_records", "jobs", "purge_expired", "schedules"]

logger = logging.getLogger(__name__)

#: Module-local registries: ``ComplianceModule.register`` loads them into
#: the composed registries (worker startup composes onto the defaults).
jobs = JobRegistry()
schedules = ScheduleRegistry()

#: ``@scheduled`` job fanning out once per tenant.
PURGE_JOB: Final = "compliance.purge_expired"

#: Five-field cron (pg_cron style): shortly after midnight.
PURGE_CRON: Final = "0 1 * * *"

ERASE_JOB: Final = "compliance.erase_kept_records"
ERASE_CRON: Final = "30 1 * * *"


@scheduled(
    PURGE_CRON,
    name=PURGE_JOB,
    queue="default",
    timeout=300.0,
    retries=1,
    while_suspended=True,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=jobs,
    schedule_registry=schedules,
)
async def purge_expired(ctx: Any) -> dict[str, Any]:
    """Delete expired export files, cancel stale previews, end lost runs (per tenant)."""
    connection = ctx.connection
    tenant_id = UUID(str(ctx.tenant_id))
    settings = s3_settings_from_env()
    client = get_s3_client(settings)
    expired = await compliance_tables.expired_export_keys(connection, tenant_id=tenant_id)
    deleted = 0
    for row in expired:
        key = row.get("storage_key")
        if key:
            ok, error = await common.delete_key(client, settings.bucket, str(key))
            if not ok:
                # Keep the key so the next run retries; the file is still
                # there and the job must not pretend otherwise.
                logger.warning(
                    "compliance purge: cannot delete %s for tenant %s: %s",
                    key,
                    tenant_id,
                    error,
                )
                continue
        await compliance_tables.mark_expired(
            connection, tenant_id=tenant_id, job_id=UUID(str(row["id"]))
        )
        deleted += 1
    stale = await compliance_tables.expire_stale_previews(connection, tenant_id=tenant_id)
    lost = await compliance_tables.fail_lost_runs(connection, tenant_id=tenant_id)
    logger.info(
        "compliance purge for tenant %s: %d export files deleted, %d stale previews cancelled,"
        " %d interrupted anonymizations marked as failed",
        tenant_id,
        deleted,
        stale,
        lost,
    )
    return {"exports_deleted": deleted, "previews_cancelled": stale, "runs_lost": lost}


@scheduled(
    ERASE_CRON,
    name=ERASE_JOB,
    queue="default",
    timeout=900.0,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=jobs,
    schedule_registry=schedules,
)
async def erase_kept_records(ctx: Any) -> dict[str, Any]:
    """Anonymize the records of finished runs whose time to be kept is over (per tenant)."""
    connection = ctx.connection
    tenant_id = UUID(str(ctx.tenant_id))
    erased = failed = 0
    for run in await compliance_tables.runs_with_kept_records(connection, tenant_id=tenant_id):
        engine = EngineHandle(
            tx=EngineTransaction(connection, tenant_id=tenant_id),
            registries=EngineRegistries(
                controllers=ControllerRegistry(),
                hooks=HookRegistry(),
                services=get_service_registry(),
            ),
            tenant_id=tenant_id,
            # Who confirmed the run. It reads nothing with their rights.
            user_id=UUID(str(run["requested_by"])),
            roles=(),
        )
        try:
            async with connection.transaction():
                erased += await kept.erase_due(engine, run)
        except Exception as exc:  # noqa: BLE001 it is tried again
            # The next run is about somebody else; this one is tried again tomorrow.
            # No traceback: its message can quote a record.
            logger.error(  # noqa: TRY400
                "compliance: kept records of run %s stay for now (%s)",
                run["id"],
                anonymize.cause(exc),
            )
            failed += 1
    return {"records_erased": erased, "runs_failed": failed}
