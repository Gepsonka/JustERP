"""Worker handlers: render queued prints to PDF (issue #51, §13.3, §20).

``printing.render_pdf`` and ``printing.render_batch`` listen for the outbox
events of a single print and of a batch or list. Each claims its row
(``queued`` -> ``rendering``), renders the pinned documents through the
sandboxed template and the version of the format the print recorded, converts
the HTML to PDF, stores the bytes in the tenant-namespaced S3 layout and ends
the print. The status claim makes the handlers idempotent on business keys, on
top of the runner's ``event_id`` redelivery dedupe, so a redelivered event
never renders twice.

**Every print ends** (issue #461):

- what can never succeed (a template that does not fit the document, no PDF
  backend, a print that takes too long) fails at once;
- anything else, such as storage that does not answer, is raised: the runner
  rolls the claim back to ``queued`` and tries again. The last attempt fails
  the print instead;
- an attempt that could not write that down, because it was cut off or its
  worker died, leaves the print ``queued``; :func:`end_overdue_prints` ends it.

A failed print leaves no file: an upload can outlive its attempt, so the same
clean-up deletes what a failed print may have stored.

A failure is stored as a reason, never as the text of the exception, and the
log names the type of an error in a template or a PDF only: both texts can
quote the document.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.data import Table
from erp_core.error_text import error_text, error_traceback
from erp_core.events import WorkerEvent, on_event
from erp_core.i18n import module_translate
from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled
from erp_core.modules.features import invalidate_feature_cache
from erp_core.storage import s3_settings_from_env

from erp_printing.batches import (
    BATCH_CHUNK_SIZE,
    BATCH_EVENT_TYPE,
    build_zip_bytes,
    update_batch_progress,
)
from erp_printing.files import (
    SILENCE_SECONDS,
    batch_pdf_key,
    batch_zip_key,
    delete_files,
    pdf_key,
    store_file,
)
from erp_printing.formats import load_version
from erp_printing.pdf import PageOptions, PdfUnavailableError, get_pdf_renderer
from erp_printing.prints import (
    PRINT_BATCH,
    PRINT_JOB,
    FailureReason,
    PrintStoppedError,
    claim_print,
    end_overdue,
    end_print,
    failed_with_files,
    forget_orphaned_input,
    mark_files_gone,
    take_input,
)
from erp_printing.sandbox import PrintTemplateError, render_html_async
from erp_printing.service import (
    RENDER_EVENT_TYPE,
    build_template_context,
    page_options_from_format,
    render_job_html,
    resolve_print_language,
    theme_for_snapshot,
    watermark_for_snapshot,
    wrap_document_html,
    wrap_list_html,
)

logger = logging.getLogger(__name__)

__all__ = ["end_overdue_prints", "render_batch", "render_pdf"]

# Of this module: the worker takes them over when the module registers.
_jobs = JobRegistry()
_schedules = ScheduleRegistry()

#: One attempt at a print may take this long; then it is too heavy. Under the
#: runner's own timeout, which could only roll the attempt back.
_PRINT_SECONDS: Final = 150.0
_BATCH_SECONDS: Final = 800.0
#: An upload that takes longer fails the attempt, also when the storage answers.
_STORE_SECONDS: Final = SILENCE_SECONDS
_PRINT_ATTEMPTS: Final = 3
_BATCH_ATTEMPTS: Final = 2


@dataclass(frozen=True, slots=True)
class _Claimed:
    """A print the worker holds: its row and what it shows."""

    id: UUID
    tenant_id: UUID
    row: Mapping[str, Any]
    content: Any


@dataclass(frozen=True, slots=True)
class _Finished:
    """A stored file: what the row keeps of it, and what made it."""

    values: dict[str, Any]
    renderer: str


class _PdfError(Exception):
    """The PDF backend cannot lay out this HTML."""


type _Produce = Callable[[Any, _Claimed], Awaitable[_Finished]]


@on_event(RENDER_EVENT_TYPE, timeout=300.0, retries=_PRINT_ATTEMPTS - 1)
async def render_pdf(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Render one print job to PDF and store it (see module docstring)."""
    try:
        job_id = UUID(str(event.payload.get("job_id")))
    except (ValueError, AttributeError) as exc:
        raise RuntimeError(f"render event carries no job_id: {exc}") from exc
    claimed = await _claim(ctx, PRINT_JOB, job_id)
    if claimed is None:
        return {"skipped": "already_claimed"}
    last = event.attempts + 1 >= _PRINT_ATTEMPTS
    outcome = await _finish(
        ctx, PRINT_JOB, claimed, _render_claimed, seconds=_PRINT_SECONDS, last=last
    )
    return {"job_id": str(job_id), **outcome}


async def _claim(ctx: Any, table: Table, print_id: UUID) -> _Claimed | None:
    tenant_id = UUID(str(ctx.tenant_id))
    taken = await claim_print(ctx.connection, table, print_id=print_id, tenant_id=tenant_id)
    if taken is None:
        logger.info("print %s for tenant %s already claimed or finished", print_id, tenant_id)
        return None
    row, content = taken
    return _Claimed(id=print_id, tenant_id=tenant_id, row=row, content=content)


async def _finish(
    ctx: Any, table: Table, claimed: _Claimed, produce: _Produce, *, seconds: float, last: bool
) -> dict[str, Any]:
    """Make the file of a claimed print and end the print, one way or the other.

    An attempt that may be repeated raises instead (not the ``last`` one).
    """
    reason: FailureReason
    try:
        if claimed.content is None:
            raise PrintStoppedError
        # A savepoint: a database error must not stop the failure from being
        # written down.
        async with asyncio.timeout(seconds), ctx.connection.transaction():
            finished = await produce(ctx, claimed)
    except PrintStoppedError:
        reason = "expired"
        logger.info("print %s was stopped", claimed.id)
    except TimeoutError:
        reason = "too_heavy"
        logger.warning("print %s took longer than %d s", claimed.id, seconds)
    except PdfUnavailableError as exc:
        reason = "unavailable"
        logger.warning("print %s: %s", claimed.id, exc)
    except (PrintTemplateError, _PdfError) as exc:
        reason = "template_error"
        cause = exc.__cause__ if isinstance(exc, _PdfError) else exc
        logger.warning("print %s cannot be rendered: %s", claimed.id, type(cause).__name__)
    except Exception as exc:
        if not last:
            raise
        reason = "no_file"
        # Not logger.exception: a database error quotes the row in its text.
        logger.error(  # noqa: TRY400
            "print %s failed in its last attempt\n%s", claimed.id, error_traceback(exc)
        )
    else:
        values = {"status": "done", **finished.values}
        await end_print(
            ctx.connection, table, print_id=claimed.id, tenant_id=claimed.tenant_id, values=values
        )
        logger.info(
            "print %s done for tenant %s via %s", claimed.id, claimed.tenant_id, finished.renderer
        )
        return {**values, "renderer": finished.renderer}
    values = {"status": "failed", "error": reason}
    await end_print(
        ctx.connection, table, print_id=claimed.id, tenant_id=claimed.tenant_id, values=values
    )
    return values


async def _to_pdf(html: str, options: PageOptions) -> bytes:
    """Typeset off the event loop, so the worker keeps its heartbeat and its timeouts."""
    renderer = get_pdf_renderer()
    try:
        return await asyncio.to_thread(renderer.render_pdf, html, options)
    except (PdfUnavailableError, PrintTemplateError):
        raise
    except Exception as exc:
        raise _PdfError from exc


async def _store(ctx: Any, claimed: _Claimed, key: str, data: bytes, *, content_type: str) -> None:
    await take_input(ctx.connection, tenant_id=claimed.tenant_id, print_id=claimed.id)
    # Without the module nobody could fetch the file, and an anonymization
    # does not end the prints of a tenant that has it switched off. Asked anew:
    # the cached answer may be from before.
    invalidate_feature_cache(str(claimed.tenant_id))
    if not await ctx.features.available("printing.end_waiting"):
        raise PrintStoppedError
    try:
        async with asyncio.timeout(_STORE_SECONDS):
            await asyncio.to_thread(
                store_file, s3_settings_from_env(), key, data, content_type=content_type
            )
    except TimeoutError as exc:
        # Not the print's fault: it may be tried again.
        raise ConnectionError("the file storage did not answer") from exc


async def _render_claimed(ctx: Any, claimed: _Claimed) -> _Finished:
    tenant_id, snapshot, row = claimed.tenant_id, claimed.content, claimed.row
    format_row = await load_version(
        ctx.connection,
        tenant_id=tenant_id,
        format_id=row["format_id"],
        version=row["format_version"],
    )
    html = await render_job_html(
        format_row,
        snapshot,
        tenant_id=tenant_id,
        tenant_name=await _tenant_name(ctx.connection, tenant_id),
        document_version=row["document_version"],
        theme=await theme_for_snapshot(ctx.connection, tenant_id, snapshot, {}),
        language=await resolve_print_language(
            ctx.connection, tenant_id=tenant_id, document=snapshot
        ),
    )
    pdf = await _to_pdf(html, page_options_from_format(format_row))
    key = pdf_key(tenant_id, claimed.id)
    await _store(ctx, claimed, key, pdf, content_type="application/pdf")
    return _Finished({"pdf_key": key, "pdf_size": len(pdf)}, get_pdf_renderer().name)


async def _tenant_name(connection: Any, tenant_id: UUID) -> str:
    name = await connection.fetchval("SELECT name FROM core.tenant WHERE id = $1", tenant_id)
    return str(name) if name else str(tenant_id)


# --------------------------------------------------------------------------
# Batch and list jobs (slice 1)
# --------------------------------------------------------------------------


@on_event(BATCH_EVENT_TYPE, timeout=900.0, retries=_BATCH_ATTEMPTS - 1)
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
    claimed = await _claim(ctx, PRINT_BATCH, batch_id)
    if claimed is None:
        return {"skipped": "already_claimed"}
    last = event.attempts + 1 >= _BATCH_ATTEMPTS
    produce = _render_list_claimed if claimed.row["mode"] == "list" else _render_batch_claimed
    outcome = await _finish(ctx, PRINT_BATCH, claimed, produce, seconds=_BATCH_SECONDS, last=last)
    ok = outcome["status"] == "done"
    key = "printing.batch.ready" if ok else f"printing.jobs.error.{outcome['error']}"
    message = module_translate("printing", key, language="en", args={"count": claimed.row["total"]})
    await _notify_batch_done(ctx, claimed, ok=ok, message=message)
    return {"batch_id": str(batch_id), **outcome}


def _stored_batch(key: str, data: bytes, mime: str, total: int) -> _Finished:
    return _Finished(
        {"result_key": key, "result_size": len(data), "result_mime": mime, "done_count": total},
        get_pdf_renderer().name,
    )


async def _render_list_claimed(ctx: Any, claimed: _Claimed) -> _Finished:
    tenant_id = claimed.tenant_id
    rows, title = claimed.content["rows"], claimed.content["title"]
    columns = json.loads(claimed.row["list_columns"])
    # Chunked progress even though the PDF is one pass: large lists still
    # report liveness without holding more than one chunk of HTML.
    done = 0
    for start in range(0, max(len(rows), 1), BATCH_CHUNK_SIZE):
        done = min(start + BATCH_CHUNK_SIZE, len(rows))
        await update_batch_progress(
            ctx.connection, batch_id=claimed.id, tenant_id=tenant_id, done_count=done
        )
    pdf = await _to_pdf(wrap_list_html(rows, columns, title=title), PageOptions())
    key = batch_pdf_key(tenant_id, claimed.id)
    await _store(ctx, claimed, key, pdf, content_type="application/pdf")
    return _stored_batch(key, pdf, "application/pdf", len(rows))


async def _render_batch_claimed(ctx: Any, claimed: _Claimed) -> _Finished:
    tenant_id = claimed.tenant_id
    snapshots: list[dict[str, Any]] = claimed.content["rows"]
    total = len(snapshots)
    format_row = await load_version(
        ctx.connection,
        tenant_id=tenant_id,
        format_id=claimed.row["format_id"],
        version=claimed.row["format_version"],
    )
    tenant_name = await _tenant_name(ctx.connection, tenant_id)
    options = page_options_from_format(format_row)
    theme_cache: dict[str, dict[str, Any]] = {}
    if claimed.row["mode"] == "combined":
        bodies: list[str] = []
        for start in range(0, max(total, 1), BATCH_CHUNK_SIZE):
            chunk = snapshots[start : start + BATCH_CHUNK_SIZE]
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
        first_ctx_doc = snapshots[0] if snapshots else {}
        first_context = build_template_context(
            first_ctx_doc,
            format_title=str(format_row.get("title") or ""),
            entity_key=str(format_row["entity_key"]),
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
        pdf = await _to_pdf(html, options)
        key = batch_pdf_key(tenant_id, claimed.id)
        await _store(ctx, claimed, key, pdf, content_type="application/pdf")
        return _stored_batch(key, pdf, "application/pdf", total)
    # mode == "zip": one PDF per document, packed as a ZIP.
    named: list[tuple[str, bytes]] = []
    for start in range(0, max(total, 1), BATCH_CHUNK_SIZE):
        chunk = snapshots[start : start + BATCH_CHUNK_SIZE]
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
            pdf = await _to_pdf(page, options)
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
    key = batch_zip_key(tenant_id, claimed.id)
    await _store(ctx, claimed, key, data, content_type="application/zip")
    return _stored_batch(key, data, "application/zip", total)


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


async def _notify_batch_done(ctx: Any, claimed: _Claimed, *, ok: bool, message: str) -> None:
    """Best-effort completion notice (never fails the batch).

    Uses ``notifications.send`` only through ``ctx.features`` with
    ``fallback="skip"``: without the notifications module this is a typed
    skip; with it, a missing template or other send error is swallowed so
    a notification problem never marks a finished print failed.
    """
    try:
        if claimed.row["requested_by"] is None:
            return
        # A savepoint: a failing notification must not undo the finished print.
        async with ctx.connection.transaction():
            await ctx.features.call(
                "notifications.send",
                ctx.connection,
                tenant_id=claimed.tenant_id,
                template="print_batch_done",
                context={
                    "entity": claimed.row["entity_key"],
                    "mode": claimed.row["mode"],
                    "ok": ok,
                    "message": message,
                    "batch_id": str(claimed.id),
                },
                recipients=[str(claimed.row["requested_by"])],
                channels=["in_app"],
                fallback="skip",
            )
    except Exception as exc:  # noqa: BLE001 - whatever it is, the print is done
        logger.debug("batch notification skipped for %s: %s", claimed.id, error_text(exc))


# --------------------------------------------------------------------------
# Clean-up
# --------------------------------------------------------------------------


@scheduled(
    "*/10 * * * *",
    name="printing.end_overdue_prints",
    queue="default",
    timeout=300.0,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=_jobs,
    schedule_registry=_schedules,
)
async def end_overdue_prints(ctx: Any) -> None:
    """End the tenant's prints that waited too long, and leave nothing of failed ones."""
    tenant_id = UUID(str(ctx.tenant_id))
    for table in (PRINT_JOB, PRINT_BATCH):
        await end_overdue(ctx.connection, table, tenant_id=tenant_id)
    await forget_orphaned_input(ctx.connection, tenant_id=tenant_id)
    await _delete_failed_files(ctx.connection, tenant_id)


async def _delete_failed_files(connection: Any, tenant_id: UUID) -> None:
    """Delete what failed prints stored, until each is marked. Best effort: the next run repeats.

    A print is marked only once it is settled, so a late upload is deleted too.
    """
    jobs = await failed_with_files(connection, PRINT_JOB, tenant_id=tenant_id)
    batches = await failed_with_files(connection, PRINT_BATCH, tenant_id=tenant_id)
    keys = [pdf_key(tenant_id, item.id) for item in jobs]
    keys += [key(tenant_id, item.id) for item in batches for key in (batch_pdf_key, batch_zip_key)]
    settings = s3_settings_from_env()
    if not keys or not settings.endpoint_url or not settings.bucket:
        return
    try:
        async with asyncio.timeout(_STORE_SECONDS):
            await asyncio.to_thread(delete_files, settings, keys)
    except Exception:
        logger.warning(
            "files of %d failed print(s) of tenant %s may be left",
            len(jobs) + len(batches),
            tenant_id,
            exc_info=True,
        )
        return
    for table, failed in ((PRINT_JOB, jobs), (PRINT_BATCH, batches)):
        settled = [item.id for item in failed if item.settled]
        await mark_files_gone(connection, table, tenant_id=tenant_id, print_ids=settled)
