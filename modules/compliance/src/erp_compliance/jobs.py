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
import time
import traceback
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core.controllers import ControllerRegistry
from erp_core.db import EngineTransaction
from erp_core.hooks import HookRegistry
from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled
from erp_core.sdk import EngineHandle, EngineRegistries
from erp_core.services import get_service_registry
from erp_core.storage import get_s3_client, s3_settings_from_env

from erp_compliance import common, kept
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
#: Seconds; new portions start in the first two thirds of them.
ERASE_TIMEOUT: Final = 900.0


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
    """Delete expired export files and cancel stale previews (per tenant)."""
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
    logger.info(
        "compliance purge for tenant %s: %d export files deleted, %d stale previews cancelled",
        tenant_id,
        deleted,
        stale,
    )
    return {"exports_deleted": deleted, "previews_cancelled": stale}


@scheduled(
    ERASE_CRON,
    name=ERASE_JOB,
    queue="default",
    timeout=ERASE_TIMEOUT,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=jobs,
    schedule_registry=schedules,
    transaction=False,
)
async def erase_kept_records(ctx: Any) -> dict[str, Any]:
    """Anonymize the records of finished runs whose time to be kept is over (per tenant).

    Each portion has a transaction of its own, so what is done stays done. What
    this night has no time for, the next one goes on with. A portion that fails is
    halved until only the record that fails is left; the halves wait until
    everything else had its turn.
    """
    tenant_id = UUID(str(ctx.tenant_id))
    stop = time.monotonic() + ERASE_TIMEOUT * 2 / 3
    async with ctx.transaction() as tx:
        waiting = await compliance_tables.runs_with_kept_records(tx.connection, tenant_id=tenant_id)
    erased = 0
    failed: set[UUID] = set()
    halves: deque[tuple[kept.Plan, Sequence[kept.Record]]] = deque()

    async def erase(planned: kept.Plan, part: Sequence[kept.Record]) -> int:
        run_id = UUID(str(planned.run["id"]))
        try:
            async with ctx.transaction() as tx:
                return await kept.erase_part(
                    _engine(tx.connection, tenant_id, planned.run), planned, part
                )
        except Exception as exc:  # noqa: BLE001 logged below, once a single record is left
            if len(part) > 1:
                middle = len(part) // 2
                halves.extend([(planned, part[:middle]), (planned, part[middle:])])
                return 0
            failed.add(run_id)
            [(entity, record_id)] = part
            logger.error(  # noqa: TRY400 see _kind
                "compliance: %s %s of run %s stays for now: %s",
                entity,
                record_id,
                run_id,
                _kind(exc),
            )
            return 0

    for run_id in waiting:
        if time.monotonic() >= stop:
            break
        try:
            async with ctx.transaction() as tx:
                planned = await _plan(tx.connection, tenant_id, run_id)
        except Exception as exc:  # noqa: BLE001 logged, without its text
            # The next run is about somebody else; this one is tried again tomorrow.
            logger.error(  # noqa: TRY400 see _kind
                "compliance: kept records of run %s stay for now: %s", run_id, _kind(exc)
            )
            failed.add(run_id)
            continue
        for part in planned.parts:
            if time.monotonic() >= stop:
                break
            erased += await erase(planned, part)
    while halves and time.monotonic() < stop:
        erased += await erase(*halves.popleft())
    failed.update(UUID(str(planned.run["id"])) for planned, _ in halves)
    return {"records_erased": erased, "runs_failed": len(failed)}


async def _plan(connection: Any, tenant_id: UUID, run_id: UUID) -> kept.Plan:
    run = await compliance_tables.get_run(connection, tenant_id=tenant_id, run_id=run_id)
    engine = _engine(connection, tenant_id, run)
    planned = await kept.plan(engine, run)
    if not planned.parts and not run["result"]["kept_rows"]:
        await kept.settle(engine, planned)
    return planned


def _kind(exc: Exception) -> str:
    """What failed and where, without the text: it can quote the record's values."""
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{type(exc).__name__} in {frame.name}, line {frame.lineno} of {frame.filename}"


def _engine(connection: Any, tenant_id: UUID, run: Mapping[str, Any]) -> EngineHandle:
    return EngineHandle(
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
