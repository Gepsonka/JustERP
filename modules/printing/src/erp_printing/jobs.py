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
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from erp_core.events import WorkerEvent, on_event
from erp_core.storage import s3_settings_from_env

from erp_printing.batches import (
    BATCH_CHUNK_SIZE,
    BATCH_EVENT_TYPE,
    batch_result_key,
    build_zip_bytes,
    claim_batch,
    fail_batch,
    finish_batch,
    update_batch_progress,
    upload_result_bytes,
)
from erp_printing.pdf import PageOptions, PdfUnavailableError, get_pdf_renderer
from erp_printing.sandbox import PrintTemplateError, render_html_async
from erp_printing.service import (
    RENDER_EVENT_TYPE,
    build_template_context,
    claim_job,
    fail_job,
    finish_job,
    load_format_for_render,
    page_options_from_format,
    pdf_storage_key,
    render_job_html,
    resolve_print_language,
    theme_for_snapshot,
    upload_pdf_bytes,
    watermark_for_snapshot,
    wrap_document_html,
    wrap_list_html,
)

logger = logging.getLogger(__name__)

__all__ = ["render_batch", "render_pdf"]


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
        logger.info("print job %s for tenant %s already claimed or finished", job_id, ctx.tenant_id)
        return {"skipped": "already_claimed"}
    try:
        return await _render_claimed(ctx, claimed)
    except (PrintTemplateError, PdfUnavailableError, RuntimeError) as exc:
        # Deterministic failure (hostile template, missing format or PDF
        # backend, input WeasyPrint chokes on): record it and return — the
        # runner would roll back a raise along with this very update, then
        # retry something that can never succeed.
        message = f"{type(exc).__name__}: {exc}"
        await fail_job(ctx.connection, job_id=claimed.id, tenant_id=tenant_id, error=message)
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
    theme = await theme_for_snapshot(ctx.connection, tenant_id, claimed.snapshot, {})
    language = await resolve_print_language(
        ctx.connection, tenant_id=tenant_id, document=claimed.snapshot
    )
    html = await render_job_html(
        format_row,
        claimed.snapshot,
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        document_version=claimed.document_version,
        theme=theme,
        language=language,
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


# --------------------------------------------------------------------------
# Batch and list jobs (slice 1)
# --------------------------------------------------------------------------


@on_event(BATCH_EVENT_TYPE, timeout=900.0, retries=1)
async def render_batch(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Render a queued batch/list job with progress (slice 1).

    Claims the batch row, renders pinned snapshots in
    ``BATCH_CHUNK_SIZE`` chunks (bounded memory; ``done_count`` advances
    per chunk), stores one PDF (``combined``/``list``) or a ZIP (``zip``),
    and notifies the requester best-effort via ``notifications.send``
    (``fallback="skip"`` so the job never depends on that module).
    Redeliveries skip via the status claim, like single renders.
    """
    try:
        batch_id = UUID(str(event.payload.get("batch_id")))
    except (ValueError, AttributeError) as exc:
        raise RuntimeError(f"batch event carries no batch_id: {exc}") from exc
    tenant_id = UUID(str(ctx.tenant_id))
    claimed = await claim_batch(ctx.connection, batch_id=batch_id, tenant_id=tenant_id)
    if claimed is None:
        logger.info(
            "print batch %s for tenant %s already claimed or finished", batch_id, ctx.tenant_id
        )
        return {"skipped": "already_claimed"}
    try:
        if claimed.mode == "list":
            return await _render_list_claimed(ctx, claimed)
        if claimed.mode in ("combined", "zip"):
            return await _render_batch_claimed(ctx, claimed)
        raise RuntimeError(f"unknown batch mode {claimed.mode!r}")
    except (PrintTemplateError, PdfUnavailableError, RuntimeError) as exc:
        message = f"{type(exc).__name__}: {exc}"
        await fail_batch(ctx.connection, batch_id=claimed.id, tenant_id=tenant_id, error=message)
        logger.warning("print batch %s failed for tenant %s: %s", batch_id, ctx.tenant_id, message)
        await _notify_batch_done(ctx, claimed, ok=False, message=message)
        return {"batch_id": str(claimed.id), "status": "failed", "error": message}


async def _render_list_claimed(ctx: Any, claimed: Any) -> dict[str, Any]:
    tenant_id = claimed.tenant_id
    rows = claimed.snapshots
    columns = claimed.list_columns or (list(rows[0].keys())[:10] if rows else ["name"])
    # Chunked progress even though the PDF is one pass: large lists still
    # report liveness without holding more than one chunk of HTML.
    done = 0
    for start in range(0, max(len(rows), 1), BATCH_CHUNK_SIZE):
        done = min(start + BATCH_CHUNK_SIZE, len(rows))
        await update_batch_progress(
            ctx.connection, batch_id=claimed.id, tenant_id=tenant_id, done_count=done
        )
    title = str((claimed.list_params or {}).get("title") or claimed.entity_key)
    html = wrap_list_html(rows, columns, title=title)
    renderer = get_pdf_renderer()
    try:
        pdf = renderer.render_pdf(html, PageOptions())
    except PdfUnavailableError:
        raise
    except Exception as exc:
        raise RuntimeError(f"PDF render failed: {exc}") from exc
    key = batch_result_key(tenant_id, claimed.id, suffix="document.pdf")
    upload_result_bytes(s3_settings_from_env(), key, pdf, content_type="application/pdf")
    await finish_batch(
        ctx.connection,
        batch_id=claimed.id,
        tenant_id=tenant_id,
        result_key=key,
        result_size=len(pdf),
        result_mime="application/pdf",
    )
    await _notify_batch_done(ctx, claimed, ok=True, message=f"{len(rows)} rows ready")
    logger.info("print batch %s done for tenant %s: %d bytes", claimed.id, tenant_id, len(pdf))
    return {"batch_id": str(claimed.id), "pdf_size": len(pdf), "renderer": renderer.name}


async def _render_batch_claimed(ctx: Any, claimed: Any) -> dict[str, Any]:
    tenant_id = claimed.tenant_id
    if claimed.format_id is None:
        raise RuntimeError("batch format is gone")
    try:
        format_row = await load_format_for_render(
            ctx.connection, tenant_id=tenant_id, format_id=claimed.format_id
        )
    except LookupError as exc:
        raise RuntimeError(f"print format is gone: {exc}") from exc
    tenant_name = await _tenant_name(ctx.connection, tenant_id)
    options = page_options_from_format(format_row)
    renderer = get_pdf_renderer()
    theme_cache: dict[str, dict[str, Any]] = {}
    if claimed.mode == "combined":
        bodies: list[str] = []
        total = len(claimed.snapshots)
        for start in range(0, max(total, 1), BATCH_CHUNK_SIZE):
            chunk = claimed.snapshots[start : start + BATCH_CHUNK_SIZE]
            for snapshot in chunk:
                bodies.append(
                    await _render_body(
                        format_row,
                        snapshot,
                        tenant_id,
                        tenant_name,
                        theme=await theme_for_snapshot(
                            ctx.connection, tenant_id, snapshot, theme_cache
                        ),
                        language=await resolve_print_language(
                            ctx.connection, tenant_id=tenant_id, document=snapshot
                        ),
                    )
                )
            await update_batch_progress(
                ctx.connection,
                batch_id=claimed.id,
                tenant_id=tenant_id,
                done_count=min(start + BATCH_CHUNK_SIZE, total),
            )
        combined = '<div style="break-after: page;"></div>'.join(bodies) or "<p>No documents</p>"
        header_first = str(format_row.get("header_first_page_html") or "")
        footer_first = str(format_row.get("footer_first_page_html") or "")
        # First-page variants render against the first snapshot for context.
        first_ctx_doc = claimed.snapshots[0] if claimed.snapshots else {}
        first_context = build_template_context(
            first_ctx_doc,
            format_title=str(format_row.get("title") or ""),
            entity_key=claimed.entity_key,
            template_version=int(format_row.get("template_version") or 1),
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            theme=await theme_for_snapshot(ctx.connection, tenant_id, first_ctx_doc, theme_cache),
            language=await resolve_print_language(
                ctx.connection, tenant_id=tenant_id, document=first_ctx_doc
            ),
        )
        header_html = str(format_row.get("header_html") or "")
        footer_html = str(format_row.get("footer_html") or "")
        header = await render_html_async(header_html, first_context) if header_html else ""
        footer = await render_html_async(footer_html, first_context) if footer_html else ""
        header_first_html = (
            await render_html_async(header_first, first_context) if header_first else ""
        )
        footer_first_html = (
            await render_html_async(footer_first, first_context) if footer_first else ""
        )
        watermark = watermark_for_snapshot(
            first_ctx_doc, show=bool(format_row.get("show_watermark", True))
        )
        html = wrap_document_html(
            combined,
            header_html=header,
            footer_html=footer,
            header_first_html=header_first_html,
            footer_first_html=footer_first_html,
            watermark=watermark,
            options=options,
            title=str(format_row.get("title") or ""),
        )
        try:
            pdf = renderer.render_pdf(html, options)
        except PdfUnavailableError:
            raise
        except Exception as exc:
            raise RuntimeError(f"PDF render failed: {exc}") from exc
        key = batch_result_key(tenant_id, claimed.id, suffix="document.pdf")
        upload_result_bytes(s3_settings_from_env(), key, pdf, content_type="application/pdf")
        await finish_batch(
            ctx.connection,
            batch_id=claimed.id,
            tenant_id=tenant_id,
            result_key=key,
            result_size=len(pdf),
            result_mime="application/pdf",
        )
        await _notify_batch_done(ctx, claimed, ok=True, message=f"{total} documents ready")
        return {"batch_id": str(claimed.id), "pdf_size": len(pdf), "renderer": renderer.name}
    # mode == "zip": one PDF per document, packed as a ZIP.
    named: list[tuple[str, bytes]] = []
    total = len(claimed.snapshots)
    for start in range(0, max(total, 1), BATCH_CHUNK_SIZE):
        chunk = claimed.snapshots[start : start + BATCH_CHUNK_SIZE]
        for index, snapshot in enumerate(chunk, start=start):
            body = await _render_body(
                format_row,
                snapshot,
                tenant_id,
                tenant_name,
                theme=await theme_for_snapshot(ctx.connection, tenant_id, snapshot, theme_cache),
            )
            page = wrap_document_html(
                body,
                header_html="",
                footer_html="",
                watermark=watermark_for_snapshot(
                    snapshot, show=bool(format_row.get("show_watermark", True))
                ),
                options=options,
                title=str(format_row.get("title") or ""),
            )
            try:
                pdf = renderer.render_pdf(page, options)
            except PdfUnavailableError:
                raise
            except Exception as exc:
                raise RuntimeError(f"PDF render failed: {exc}") from exc
            label = (
                str(snapshot.get("name") or f"doc-{index + 1}").replace("/", "-")[:60]
                or f"doc-{index + 1}"
            )
            named.append((f"{index + 1:04d}-{label}.pdf", pdf))
        await update_batch_progress(
            ctx.connection,
            batch_id=claimed.id,
            tenant_id=tenant_id,
            done_count=min(start + BATCH_CHUNK_SIZE, total),
        )
    data = build_zip_bytes(named)
    key = batch_result_key(tenant_id, claimed.id, suffix="documents.zip")
    upload_result_bytes(s3_settings_from_env(), key, data, content_type="application/zip")
    await finish_batch(
        ctx.connection,
        batch_id=claimed.id,
        tenant_id=tenant_id,
        result_key=key,
        result_size=len(data),
        result_mime="application/zip",
    )
    await _notify_batch_done(ctx, claimed, ok=True, message=f"{total} documents ready")
    return {"batch_id": str(claimed.id), "result_size": len(data), "renderer": renderer.name}


async def _render_body(
    format_row: Any,
    snapshot: dict[str, Any],
    tenant_id: UUID,
    tenant_name: str,
    *,
    theme: Mapping[str, Any] | None,
    language: str | None = None,
) -> str:
    context = build_template_context(
        snapshot,
        format_title=str(format_row.get("title") or ""),
        entity_key=str(format_row.get("entity_key") or ""),
        template_version=int(format_row.get("template_version") or 1),
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        document_version=int(snapshot.get("version") or 1),
        theme=theme,
        language=language,
    )
    return await render_html_async(str(format_row.get("template") or ""), context)


async def _notify_batch_done(ctx: Any, claimed: Any, *, ok: bool, message: str) -> None:
    """Best-effort completion notice (never fails the batch).

    Uses ``notifications.send`` only through ``ctx.features`` with
    ``fallback="skip"``: without the notifications module this is a typed
    skip; with it, a missing template or other send error is swallowed so
    a notification problem never marks a finished print failed.
    """
    try:
        if claimed.requested_by is None:
            return
        # A savepoint: a failing notification must not undo the finished print.
        async with ctx.connection.transaction():
            await ctx.features.call(
                "notifications.send",
                ctx.connection,
                tenant_id=claimed.tenant_id,
                template="print_batch_done",
                context={
                    "entity": claimed.entity_key,
                    "mode": claimed.mode,
                    "ok": ok,
                    "message": message,
                    "batch_id": str(claimed.id),
                },
                recipients=[str(claimed.requested_by)],
                channels=["in_app"],
                fallback="skip",
            )
    except Exception:
        logger.debug("batch notification skipped for %s", claimed.id, exc_info=True)
