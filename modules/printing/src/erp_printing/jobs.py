"""Worker handler: render a queued print job to PDF (issue #51, §13.3, §20).

``printing.render_pdf`` listens for ``printing.render_requested`` outbox
events: it claims the job row (``queued`` -> ``rendering``), renders the
pinned snapshot through the sandboxed template, converts the HTML to
PDF, stores the bytes in the tenant-namespaced S3 layout, and marks the
job ``done`` (or ``failed`` with the error). The status claim makes the
handler idempotent on business keys — on top of the runner's
``event_id`` redelivery dedupe — so a redelivered event never renders
twice.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from erp_core.events import WorkerEvent, on_event
from erp_core.storage import s3_settings_from_env

from erp_printing.pdf import PdfUnavailableError, get_pdf_renderer
from erp_printing.sandbox import PrintTemplateError
from erp_printing.service import (
    RENDER_EVENT_TYPE,
    claim_job,
    fail_job,
    finish_job,
    load_format_for_render,
    page_options_from_format,
    pdf_storage_key,
    render_job_html,
    upload_pdf_bytes,
)

logger = logging.getLogger(__name__)

__all__ = ["render_pdf"]


@on_event(RENDER_EVENT_TYPE, timeout=300.0, retries=2)
async def render_pdf(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Render one print job to PDF and store it (see module docstring)."""
    try:
        job_id = UUID(str(event.payload.get("job_id")))
    except (ValueError, AttributeError) as exc:
        raise RuntimeError(f"render event carries no job_id: {exc}") from exc
    tenant_id = UUID(str(ctx.tenant_id))
    claimed = await claim_job(ctx.connection, job_id=job_id, tenant_id=tenant_id)
    if claimed is None:
        logger.info(
            "print job %s for tenant %s already claimed or finished", job_id, ctx.tenant_id
        )
        return {"skipped": "already_claimed"}
    try:
        return await _render_claimed(ctx, claimed)
    except (PrintTemplateError, PdfUnavailableError, RuntimeError) as exc:
        # Deterministic failure (hostile template, missing format or PDF
        # backend, input WeasyPrint chokes on): record it and return — the
        # runner would roll back a raise along with this very update, then
        # retry something that can never succeed.
        message = f"{type(exc).__name__}: {exc}"
        await fail_job(
            ctx.connection, job_id=claimed.id, tenant_id=tenant_id, error=message
        )
        logger.warning("print job %s failed for tenant %s: %s", job_id, ctx.tenant_id, message)
        return {"job_id": str(claimed.id), "status": "failed", "error": message}
    # Anything else (S3 blip, crash before the store) propagates: the
    # runner rolls the claim back to ``queued`` and retries with backoff.


async def _render_claimed(ctx: Any, claimed: Any) -> dict[str, Any]:
    tenant_id = claimed.tenant_id
    try:
        format_row = await load_format_for_render(
            ctx.connection, tenant_id=tenant_id, format_id=claimed.format_id
        )
    except LookupError as exc:
        raise RuntimeError(f"print format is gone: {exc}") from exc
    tenant_name = await _tenant_name(ctx.connection, tenant_id)
    html = await render_job_html(
        format_row,
        claimed.snapshot,
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        document_version=claimed.document_version,
    )
    renderer = get_pdf_renderer()
    try:
        pdf = renderer.render_pdf(html, page_options_from_format(format_row))
    except PdfUnavailableError:
        raise
    except PrintTemplateError:
        raise
    except Exception as exc:
        raise RuntimeError(f"PDF render failed: {exc}") from exc
    key = pdf_storage_key(tenant_id, claimed.id)
    upload_pdf_bytes(s3_settings_from_env(), key, pdf)
    await finish_job(
        ctx.connection,
        job_id=claimed.id,
        tenant_id=tenant_id,
        pdf_key=key,
        pdf_size=len(pdf),
    )
    logger.info(
        "print job %s done for tenant %s: %d bytes via %s",
        claimed.id,
        tenant_id,
        len(pdf),
        renderer.name,
    )
    return {"job_id": str(claimed.id), "pdf_size": len(pdf), "renderer": renderer.name}


async def _tenant_name(connection: Any, tenant_id: UUID) -> str:
    name = await connection.fetchval("SELECT name FROM core.tenant WHERE id = $1", tenant_id)
    return str(name) if name else str(tenant_id)
