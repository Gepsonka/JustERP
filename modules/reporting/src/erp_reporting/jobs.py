"""Worker handler: render a queued report run or export (issue #53, §13.3).

``reporting.export_requested`` wakes the worker for a ``pending`` run
row: the handler claims the row (``pending`` -> ``running``), rebuilds
the REQUESTER's engine (tenant, user, and the roles they have now: who
lost the export right since gets no file), re-runs the report (record
rules apply exactly as in the interactive run), renders CSV/XLSX
into the tenant-namespaced S3 layout, marks the row ``done`` (or
``failed`` with the error), and notifies through ``notifications.send``
with ``fallback="skip"``. PDF runs are rejected at enqueue in this
slice (see ``create_run``); the worker keeps its deterministic failure
for direct callers. The status claim makes
the handler idempotent, so a redelivered event never renders twice.

``reporting.delete_expired_files`` runs every ten minutes per tenant.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.db import EngineTransaction, current_roles_for, is_member_active
from erp_core.error_text import error_traceback
from erp_core.events import WorkerEvent, on_event
from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled
from erp_core.sdk.files import hold_off_erasure
from erp_core.sdk.language import explain
from erp_core.storage import s3_settings_from_env

from erp_reporting import access as _access
from erp_reporting import service as _service
from erp_reporting.exports import (
    CONTENT_TYPES,
    EXPORT_EVENT_TYPE,
    delete_result_files,
    export_storage_key,
    upload_result_bytes,
)
from erp_reporting.groups import report_text

logger = logging.getLogger(__name__)

__all__ = ["delete_expired_files", "render_export"]

# Own registries: registering the module is what puts the job on the shared ones.
_jobs: Final = JobRegistry()
_schedules: Final = ScheduleRegistry()


_ATTEMPTS: Final = 3

#: The errors a person can do something about, and what they are told.
_REFUSALS: Final = (
    (errors.ValidationError, "reporting.files.unfit"),
    (errors.PermissionDenied, "reporting.files.no_access"),
    (errors.NotFound, "reporting.files.missing"),
)


@on_event(EXPORT_EVENT_TYPE, timeout=300.0, retries=_ATTEMPTS - 1)
async def render_export(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Render one queued report run to S3 and notify (see module docstring)."""
    try:
        run_id = UUID(str(event.payload.get("run_id")))
    except (ValueError, AttributeError) as exc:
        raise RuntimeError(f"report event carries no run_id: {exc}") from exc
    tenant_id = UUID(str(ctx.tenant_id))
    # Raises when an anonymization takes longer: the run stays pending and the
    # next attempt reads the new values.
    await hold_off_erasure(ctx.connection, tenant_id=tenant_id, module="reporting", wait="60s")
    claimed = await _service.claim_run(ctx.connection, run_id=run_id, tenant_id=tenant_id)
    if claimed is None:
        logger.info(
            "report run %s for tenant %s already claimed or finished", run_id, ctx.tenant_id
        )
        return {"skipped": "already_claimed"}
    try:
        # A savepoint: a database error must not stop the failure from being
        # written down.
        async with ctx.connection.transaction():
            return await _render_claimed(ctx, claimed)
    except Exception as exc:
        # An S3 blip or the like: the runner rolls the claim back to
        # ``pending`` and tries again with backoff, unless this was the last
        # attempt. A deterministic failure (unknown report, bad definition,
        # missing storage, a statement the database refuses or gives up on) is
        # recorded at once: the next attempt would end the same way.
        final = isinstance(
            exc, (ValueError, RuntimeError, errors.DomainError, asyncpg.PostgresError)
        )
        if not final and event.attempts + 1 < _ATTEMPTS:
            raise
        message = _reason(exc, claimed.language)
        await _service.fail_run(
            ctx.connection, run_id=claimed.id, tenant_id=tenant_id, error=message
        )
        # Not the text of the error: a database error quotes the row in it.
        logger.warning(
            "report run %s failed for tenant %s\n%s", run_id, ctx.tenant_id, error_traceback(exc)
        )
        return {"run_id": str(claimed.id), "status": "failed", "error": message}


def _reason(exc: Exception, language: str) -> str:
    """What the person is told, in their language.

    Only a refusal says more than that it failed: every other error has words
    for developers, statements and addresses included. One without a code has
    no translation, so its kind has to do.
    """
    if isinstance(exc, asyncpg.QueryCanceledError):
        return report_text("reporting.files.too_long", language)
    kind = next((text for refusal, text in _REFUSALS if isinstance(exc, refusal)), None)
    if kind is None:
        return report_text("reporting.files.failed", language)
    if isinstance(exc, errors.DomainError) and exc.code:
        return explain(exc, language=language)[0]["message"]
    return report_text(kind, language)


async def _render_claimed(ctx: Any, claimed: Any) -> dict[str, Any]:
    from erp_core.sdk import EngineHandle

    tenant_id = claimed.tenant_id
    requester = claimed.requested_by
    if requester is None or not await is_member_active(
        ctx.connection, tenant_id=tenant_id, user_id=requester
    ):
        raise errors.PermissionDenied("The person who asked for this report is no longer a member")
    tx = EngineTransaction(ctx.connection, tenant_id=tenant_id)
    engine = EngineHandle(
        tx=tx,
        registries=_worker_registries(),
        tenant_id=tenant_id,
        user_id=requester,
        roles=await current_roles_for(ctx.connection, tenant_id=tenant_id, user_id=requester),
    )
    source = await _service.source_of(engine, claimed)
    await _access.require_export(engine, source)
    result = await _service.execute_run(engine, claimed, source)
    _, content_type = CONTENT_TYPES[claimed.format]
    key = export_storage_key(tenant_id, claimed.id, claimed.format)
    upload_result_bytes(s3_settings_from_env(), key, result.data, content_type=content_type)
    await _service.finish_run(
        ctx.connection,
        run_id=claimed.id,
        tenant_id=tenant_id,
        result_key=key,
        result_size=len(result.data),
        total_rows=result.total_rows,
        found_rows=result.found_rows,
        shown=await _access.shown_by(engine, source),
    )
    await _service.notify_run_done(ctx, claimed, result)
    logger.info(
        "report run %s done for tenant %s: %d bytes via %s",
        claimed.id,
        ctx.tenant_id,
        len(result.data),
        claimed.format,
    )
    return {"run_id": str(claimed.id), "status": "done", "result_size": len(result.data)}


@scheduled(
    "*/10 * * * *",
    name="reporting.delete_expired_files",
    queue="default",
    timeout=300.0,
    retries=1,
    registry=_jobs,
    schedule_registry=_schedules,
)
async def delete_expired_files(ctx: Any) -> None:
    """End and empty the tenant's runs whose time is over, and delete the files of expired ones.

    Every ten minutes, because an anonymization expires all runs and leaves
    their files to this job.
    """
    tenant_id = UUID(str(ctx.tenant_id))
    ended = await _service.end_overdue(ctx.connection, tenant_id=tenant_id)
    if ended:
        logger.warning("%d report run(s) of tenant %s waited too long", ended, tenant_id)
    await _service.forget_runs(ctx.connection, tenant_id=tenant_id, overdue_only=True)
    expired = await _service.expired_with_file(ctx.connection, tenant_id=tenant_id)
    settings = s3_settings_from_env()
    if not expired or not settings.endpoint_url or not settings.bucket:
        return
    # From the id, not from the row: an attempt that broke off after its
    # upload left a file no row points to.
    files = {export_storage_key(tenant_id, run_id, suffix): run_id for run_id, suffix in expired}
    try:
        kept = await asyncio.to_thread(delete_result_files, settings, list(files))
    except Exception:
        # Not marked, so the next run tries again. Raising would also undo
        # what was emptied above.
        logger.warning(
            "could not delete the files of %d expired report run(s) of tenant %s",
            len(expired),
            tenant_id,
            exc_info=True,
        )
        return
    if kept:
        logger.warning(
            "the storage refused to delete %d expired report file(s) of tenant %s,"
            " trying again after the others: %s",
            len(kept),
            tenant_id,
            ", ".join(f"{key} ({reason})" for key, reason in list(kept.items())[:5]),
        )
        await _service.put_off_files(
            ctx.connection, [files[key] for key in kept if key in files], tenant_id=tenant_id
        )
    await _service.mark_files_gone(
        ctx.connection,
        [run_id for key, run_id in files.items() if key not in kept],
        tenant_id=tenant_id,
    )


def _worker_registries() -> Any:
    """Minimal registries for worker-side report runs (reads only).

    Report runs never write documents and never fire hooks, so empty
    controller/hook registries are exact; ``services`` comes from the
    process registry for ``ctx.services.optional`` callers down the line.
    Imported lazily: the worker image ships the API codebase (one backend
    image for api, worker and migrate), but module code must not import
    it at module load time.
    """
    from erp_core.controllers import ControllerRegistry
    from erp_core.hooks import HookRegistry
    from erp_core.sdk import EngineRegistries
    from erp_core.services import get_service_registry

    return EngineRegistries(
        controllers=ControllerRegistry(),
        hooks=HookRegistry(),
        services=get_service_registry(),
    )
