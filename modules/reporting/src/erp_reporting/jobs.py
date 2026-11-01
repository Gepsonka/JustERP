"""Worker handler: render a queued report run or export (issue #53, §13.3).

``reporting.export_requested`` wakes the worker for a ``pending`` run
row: the handler claims the row (``pending`` -> ``running``), rebuilds
the REQUESTER's engine (tenant, user, roles recorded at enqueue time —
later role changes never leak rows into an old run), re-runs the report
(record rules apply exactly as in the interactive run), renders CSV/XLSX
into the tenant-namespaced S3 layout, marks the row ``done`` (or
``failed`` with the error), and notifies through ``notifications.send``
with ``fallback="skip"``. PDF runs are rejected at enqueue in this
slice (see ``create_run``); the worker keeps its deterministic failure
for direct callers. The status claim makes
the handler idempotent, so a redelivered event never renders twice.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.db import EngineTransaction
from erp_core.events import WorkerEvent, on_event
from erp_core.storage import s3_settings_from_env

from erp_reporting import service as _service
from erp_reporting.exports import (
    EXPORT_EVENT_TYPE,
    export_storage_key,
    upload_result_bytes,
)

logger = logging.getLogger(__name__)

__all__ = ["render_export"]


@on_event(EXPORT_EVENT_TYPE, timeout=300.0, retries=2)
async def render_export(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Render one queued report run to S3 and notify (see module docstring)."""
    try:
        run_id = UUID(str(event.payload.get("run_id")))
    except (ValueError, AttributeError) as exc:
        raise RuntimeError(f"report event carries no run_id: {exc}") from exc
    tenant_id = UUID(str(ctx.tenant_id))
    claimed = await _service.claim_run(ctx.connection, run_id=run_id, tenant_id=tenant_id)
    if claimed is None:
        logger.info(
            "report run %s for tenant %s already claimed or finished", run_id, ctx.tenant_id
        )
        return {"skipped": "already_claimed"}
    try:
        return await _render_claimed(ctx, claimed)
    except (ValueError, RuntimeError, errors.DomainError) as exc:
        # Deterministic failure (unknown report, bad definition, missing
        # storage, disabled printing feature): record it and return — the
        # runner would roll back a raise along with this very update, then
        # retry something that can never succeed.
        message = f"{type(exc).__name__}: {exc}"
        await _service.fail_run(
            ctx.connection, run_id=claimed.id, tenant_id=tenant_id, error=message
        )
        logger.warning("report run %s failed for tenant %s: %s", run_id, ctx.tenant_id, message)
        return {"run_id": str(claimed.id), "status": "failed", "error": message}
    # Anything else (S3 blip, crash before the store) propagates: the
    # runner rolls the claim back to ``pending`` and retries with backoff.


async def _render_claimed(ctx: Any, claimed: Any) -> dict[str, Any]:
    from erp_api.resource.compiled import EngineHandle

    from erp_reporting.exports import download_url_for_run

    tenant_id = claimed.tenant_id
    tx = EngineTransaction(ctx.connection, tenant_id=tenant_id)
    engine = EngineHandle(
        tx=tx,
        registries=_worker_registries(),
        tenant_id=tenant_id,
        user_id=claimed.requested_by or tenant_id,
        roles=claimed.roles,
    )
    result = await _service.execute_run(engine, claimed)
    suffix = {"csv": "csv", "xlsx": "xlsx", "pdf": "pdf"}[claimed.format]
    content_types = {
        "csv": "text/csv",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf",
    }
    content_type = content_types[claimed.format]
    key = export_storage_key(tenant_id, claimed.id, suffix)
    upload_result_bytes(s3_settings_from_env(), key, result.data, content_type=content_type)
    await _service.finish_run(
        ctx.connection,
        run_id=claimed.id,
        tenant_id=tenant_id,
        result_key=key,
        result_size=len(result.data),
        total_rows=result.total_rows,
    )
    link = download_url_for_run(
        s3_settings_from_env(), key, filename=result.filename, content_type=content_type
    )
    await _service.notify_run_done(ctx, claimed, link=link)
    logger.info(
        "report run %s done for tenant %s: %d bytes via %s",
        claimed.id,
        ctx.tenant_id,
        len(result.data),
        claimed.format,
    )
    return {"run_id": str(claimed.id), "status": "done", "result_size": len(result.data)}


def _worker_registries() -> Any:
    """Minimal registries for worker-side report runs (reads only).

    Report runs never write documents and never fire hooks, so empty
    controller/hook registries are exact; ``services`` comes from the
    process registry for ``ctx.services.optional`` callers down the line.
    Imported lazily: the worker image ships the API codebase (one backend
    image for api, worker and migrate), but module code must not import
    it at module load time.
    """
    from erp_api.registries import EngineRegistries
    from erp_core.controllers import ControllerRegistry
    from erp_core.hooks import HookRegistry
    from erp_core.services import get_service_registry

    return EngineRegistries(
        controllers=ControllerRegistry(),
        hooks=HookRegistry(),
        services=get_service_registry(),
    )
