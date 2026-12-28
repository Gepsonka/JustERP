"""Worker handlers: render queued prints to PDF (issue #51, §13.3, §20).

``printing.render_pdf`` makes a single print, ``printing.render_batch`` a batch
or a list. Both are jobs on the ``long`` queue, where a company has one of each
running, so a batch holds up neither its colleagues nor another company
(:mod:`erp_worker.places`). Each claims its row
(``queued`` -> ``rendering``), renders the pinned documents through the
sandboxed template and the version of the format the print recorded, converts
the HTML to PDF, stores the bytes in the tenant-namespaced S3 layout and ends
the print. The status claim makes the jobs idempotent, so a message delivered
twice never renders twice.

**Every print ends** (issue #461):

- what can never succeed (a template that does not fit the document, no PDF
  backend, a layout that takes too long, too much memory or crashes the
  typesetter) fails at once;
- a print that would wait for an anonymization goes back to the queue, and
  that is no attempt;
- anything else, such as storage that does not answer, is raised: the runner
  rolls the claim back to ``queued`` and tries again. The last attempt fails
  the print instead;
- an attempt that could not write that down, because it was cut off or its
  worker died, leaves the print ``queued``; :func:`end_overdue_prints` ends it.

A failed print leaves no file: an upload can outlive its attempt, so
:func:`delete_leftovers` deletes what a failed print may have stored, also while
the tenant is suspended.

A failure is stored as a reason, never as the text of the exception, and the
log names the type of an error in a template or a PDF only: both texts can
quote the document.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.child_process import ChildBusyError, ChildCaller, ChildError
from erp_core.custom_entities.applied import entity_facts
from erp_core.data import Table
from erp_core.error_text import error_text, error_traceback
from erp_core.events import TryLaterError
from erp_core.i18n import module_translate
from erp_core.jobs import JobRegistry, ScheduleRegistry, job, scheduled
from erp_core.modules.features import invalidate_feature_cache
from erp_core.sdk.files import MY_FILES_PAGE
from erp_core.sdk.language import reader_language
from erp_core.storage import s3_settings_from_env
from erp_core.time_zones import use_time_zone

from erp_printing.batches import (
    BATCH_CHUNK_SIZE,
    build_zip_bytes,
    update_batch_progress,
)
from erp_printing.filenames import (
    batch_file_name,
    document_file_name,
    list_file_name,
    without_doubles,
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
from erp_printing.pdf import PageOptions, PdfUnavailableError, pdf_backend_name
from erp_printing.prints import (
    BATCH_JOB,
    PRINT_BATCH,
    PRINT_JOB,
    PRINT_QUEUE,
    RENDER_JOB,
    AnonymizingError,
    FailureReason,
    PrintStoppedError,
    claim_print,
    end_overdue,
    end_print,
    failed_with_files,
    forget_orphaned_input,
    mark_files_gone,
    seconds_waited,
    take_input,
)
from erp_printing.rendering import PdfLayoutError, render_pdfs, stop_reason
from erp_printing.sandbox import PrintTemplateError, TemplateStoppedError
from erp_printing.service import (
    build_template_context,
    page_options_from_format,
    render_format_page,
    render_job_html,
    resolve_print_language,
    theme_for_snapshot,
    wrap_list_html,
)

logger = logging.getLogger(__name__)

__all__ = ["delete_leftovers", "end_overdue_prints", "render_batch", "render_pdf"]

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
#: Without a place for a child process, or when an anonymization took the input.
_LATER_SECONDS: Final = 15.0
#: Behind an anonymization a print looks again after a quarter of the time it has
#: waited, at least and at most after so long.
_SOONEST_SECONDS: Final = 2.0
_LATEST_SECONDS: Final = 60.0
#: The ``long`` queue starts no more jobs than there are places for a child.
_PLACE_SECONDS: Final = 5.0


@dataclass(frozen=True, slots=True)
class _Claimed:
    """A print the worker holds: its row and what it shows."""

    id: UUID
    tenant_id: UUID
    row: Mapping[str, Any]
    content: Any
    #: How long one attempt may take.
    seconds: float
    #: The job, which has a place for a child process of its own.
    kind: str

    @property
    def caller(self) -> ChildCaller:
        return ChildCaller(self.tenant_id, _PLACE_SECONDS, self.kind)


@dataclass(frozen=True, slots=True)
class _Finished:
    """A stored file: what the row keeps of it, and what made it."""

    values: dict[str, Any]
    renderer: str


type _Produce = Callable[[Any, _Claimed], Awaitable[_Finished]]


@job(
    name=RENDER_JOB,
    queue=PRINT_QUEUE,
    timeout=300.0,
    retries=_PRINT_ATTEMPTS - 1,
    registry=_jobs,
)
async def render_pdf(ctx: Any, job_id: str) -> dict[str, Any]:
    """Render one print job to PDF and store it (see module docstring)."""
    claimed = await _claim(ctx, PRINT_JOB, UUID(job_id), seconds=_PRINT_SECONDS, kind=RENDER_JOB)
    if claimed is None:
        return {"skipped": "already_claimed"}
    last = ctx.attempts + 1 >= _PRINT_ATTEMPTS
    outcome = await _finish(ctx, PRINT_JOB, claimed, _render_claimed, last=last)
    return {"job_id": job_id, **outcome}


async def _claim(
    ctx: Any, table: Table, print_id: UUID, *, seconds: float, kind: str
) -> _Claimed | None:
    tenant_id = UUID(str(ctx.tenant_id))
    try:
        taken = await claim_print(ctx.connection, table, print_id=print_id, tenant_id=tenant_id)
    except AnonymizingError as exc:
        waited = await seconds_waited(ctx.connection, table, print_id=print_id, tenant_id=tenant_id)
        raise TryLaterError(min(max(waited / 4, _SOONEST_SECONDS), _LATEST_SECONDS)) from exc
    if taken is None:
        logger.info("print %s for tenant %s already claimed or finished", print_id, tenant_id)
        return None
    row, content = taken
    return _Claimed(print_id, tenant_id, row, content, seconds, kind)


async def _finish(
    ctx: Any, table: Table, claimed: _Claimed, produce: _Produce, *, last: bool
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
        async with asyncio.timeout(claimed.seconds), ctx.connection.transaction():
            with use_time_zone(claimed.content.get("time_zone")):
                finished = await produce(ctx, claimed)
    except PrintStoppedError:
        reason = "expired"
        logger.info("print %s was stopped", claimed.id)
    except (AnonymizingError, ChildBusyError) as exc:
        raise TryLaterError(_LATER_SECONDS) from exc
    except TimeoutError:
        reason = "too_heavy"
        logger.warning("print %s took longer than %d s", claimed.id, claimed.seconds)
    except (ChildError, TemplateStoppedError) as exc:
        reason = stop_reason(exc)
        logger.warning("print %s was stopped: %s (%s)", claimed.id, reason, exc)
    except PdfUnavailableError as exc:
        reason = "unavailable"
        logger.warning("print %s: %s", claimed.id, exc)
    except PdfLayoutError as exc:
        reason = "template_error"
        logger.warning("print %s cannot be laid out: %s", claimed.id, exc)
    except PrintTemplateError as exc:
        reason = "template_error"
        logger.warning("print %s cannot be rendered: %s", claimed.id, type(exc).__name__)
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


async def _store(ctx: Any, claimed: _Claimed, key: str, data: bytes, *, filename: str) -> None:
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
                store_file, s3_settings_from_env(), key, data, filename=filename
            )
    except TimeoutError as exc:
        # Not the print's fault: it may be tried again.
        raise ConnectionError("the file storage did not answer") from exc


async def _render_claimed(ctx: Any, claimed: _Claimed) -> _Finished:
    tenant_id, row = claimed.tenant_id, claimed.row
    [snapshot] = claimed.content["rows"]
    format_row = await load_version(
        ctx.connection,
        tenant_id=tenant_id,
        format_id=row["format_id"],
        version=row["format_version"],
    )
    language = await resolve_print_language(ctx.connection, tenant_id=tenant_id, document=snapshot)
    html = await render_job_html(
        format_row,
        snapshot,
        tenant_id=tenant_id,
        tenant_name=await _tenant_name(ctx.connection, tenant_id),
        caller=claimed.caller,
        document_version=row["document_version"],
        theme=await theme_for_snapshot(ctx.connection, tenant_id, snapshot, {}),
        language=language,
        titles=claimed.content["titles"],
    )
    [pdf] = await render_pdfs(
        [html], page_options_from_format(format_row), seconds=claimed.seconds, caller=claimed.caller
    )
    key = pdf_key(tenant_id, claimed.id)
    name = document_file_name(format_row, snapshot, language)
    await _store(ctx, claimed, key, pdf, filename=f"{name}.pdf")
    return _Finished({"pdf_key": key, "pdf_size": len(pdf)}, pdf_backend_name())


async def _tenant_name(connection: Any, tenant_id: UUID) -> str:
    name = await connection.fetchval("SELECT name FROM core.tenant WHERE id = $1", tenant_id)
    return str(name) if name else str(tenant_id)


# --------------------------------------------------------------------------
# Batch and list jobs (slice 1)
# --------------------------------------------------------------------------


@job(
    name=BATCH_JOB,
    queue=PRINT_QUEUE,
    timeout=900.0,
    retries=_BATCH_ATTEMPTS - 1,
    bulk=True,
    registry=_jobs,
)
async def render_batch(ctx: Any, batch_id: str) -> dict[str, Any]:
    """Render a queued batch/list job with progress (slice 1).

    Claims the batch row, renders pinned snapshots in
    ``BATCH_CHUNK_SIZE`` chunks (bounded memory; ``done_count`` advances
    per chunk), stores one PDF (``combined``/``list``) or a ZIP (``zip``),
    and notifies the requester best-effort via ``notifications.send``
    (``fallback="skip"`` so the job never depends on that module).
    Redeliveries skip via the status claim, like single renders.
    """
    claimed = await _claim(ctx, PRINT_BATCH, UUID(batch_id), seconds=_BATCH_SECONDS, kind=BATCH_JOB)
    if claimed is None:
        return {"skipped": "already_claimed"}
    last = ctx.attempts + 1 >= _BATCH_ATTEMPTS
    produce = _render_list_claimed if claimed.row["mode"] == "list" else _render_batch_claimed
    outcome = await _finish(ctx, PRINT_BATCH, claimed, produce, last=last)
    await _notify_batch_done(ctx, claimed, error=outcome.get("error"))
    return {"batch_id": batch_id, **outcome}


def _stored_batch(key: str, data: bytes, mime: str, total: int) -> _Finished:
    return _Finished(
        {"result_key": key, "result_size": len(data), "result_mime": mime, "done_count": total},
        pdf_backend_name(),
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
    page = wrap_list_html(
        rows,
        columns,
        title=title,
        titles=claimed.content["titles"],
        links=claimed.content["links"],
    )
    [pdf] = await render_pdfs([page], PageOptions(), seconds=claimed.seconds, caller=claimed.caller)
    key = batch_pdf_key(tenant_id, claimed.id)
    language = await resolve_print_language(ctx.connection, tenant_id=tenant_id, document={})
    entity_key = str(claimed.row["entity_key"])
    facts = await entity_facts(ctx.connection, tenant_id=tenant_id, keys=[entity_key])
    entity = {
        "entity_key": entity_key,
        "entity_label": facts[entity_key].label if entity_key in facts else None,
    }
    await _store(ctx, claimed, key, pdf, filename=f"{list_file_name(entity, language)}.pdf")
    return _stored_batch(key, pdf, "application/pdf", len(rows))


async def _render_batch_claimed(ctx: Any, claimed: _Claimed) -> _Finished:
    tenant_id = claimed.tenant_id
    snapshots: list[dict[str, Any]] = claimed.content["rows"]
    format_row = await load_version(
        ctx.connection,
        tenant_id=tenant_id,
        format_id=claimed.row["format_id"],
        version=claimed.row["format_version"],
    )
    tenant_name = await _tenant_name(ctx.connection, tenant_id)
    themes: dict[str, dict[str, Any]] = {}
    # By the language a document asks for: the others share the company's.
    languages: dict[str, str | None] = {}

    async def context_of(snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """What a single print of the document would show."""
        wanted = str(snapshot.get("language") or "")
        if wanted not in languages:
            languages[wanted] = await resolve_print_language(
                ctx.connection, tenant_id=tenant_id, document=snapshot
            )
        return build_template_context(
            snapshot,
            format_title=str(format_row.get("title") or ""),
            entity_key=str(format_row["entity_key"]),
            template_version=int(format_row.get("template_version") or 1),
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            document_version=int(snapshot.get("version") or 1),
            theme=await theme_for_snapshot(ctx.connection, tenant_id, snapshot, themes),
            language=languages[wanted],
            titles=claimed.content["titles"],
            submittable=bool(format_row["is_submittable"]),
        )

    produce = _combined if claimed.row["mode"] == "combined" else _zipped
    return await produce(ctx, claimed, format_row, snapshots, context_of)


type _ContextOf = Callable[[Mapping[str, Any]], Awaitable[dict[str, Any]]]


async def _combined(
    ctx: Any,
    claimed: _Claimed,
    format_row: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
    context_of: _ContextOf,
) -> _Finished:
    """One PDF of all documents, each with the pages of a single print."""
    pages: list[str] = []
    language: str | None = None
    async for chunk in _chunks(ctx, claimed, snapshots):
        for snapshot in chunk:
            context = await context_of(snapshot)
            language = language if pages else context["locale"]
            pages.append(await render_format_page(format_row, context, caller=claimed.caller))
    [pdf] = await render_pdfs(
        pages,
        page_options_from_format(format_row),
        seconds=claimed.seconds,
        caller=claimed.caller,
        joined=True,
    )
    key = batch_pdf_key(claimed.tenant_id, claimed.id)
    name = batch_file_name(format_row, snapshots, language)
    await _store(ctx, claimed, key, pdf, filename=f"{name}.pdf")
    return _stored_batch(key, pdf, "application/pdf", len(snapshots))


async def _zipped(
    ctx: Any,
    claimed: _Claimed,
    format_row: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
    context_of: _ContextOf,
) -> _Finished:
    """One PDF per document, each as a single print makes it, packed as a ZIP."""
    options = page_options_from_format(format_row)
    names: list[str] = []
    files: list[bytes] = []
    languages: list[str | None] = []
    async for chunk in _chunks(ctx, claimed, snapshots):
        contexts = [await context_of(snapshot) for snapshot in chunk]
        pages = [
            await render_format_page(format_row, context, caller=claimed.caller)
            for context in contexts
        ]
        files += await render_pdfs(pages, options, seconds=claimed.seconds, caller=claimed.caller)
        for snapshot, context in zip(chunk, contexts, strict=True):
            languages.append(context["locale"])
            names.append(document_file_name(format_row, snapshot, context["locale"]))
    entries = [f"{name}.pdf" for name in without_doubles(names)]
    data = build_zip_bytes(list(zip(entries, files, strict=True)))
    key = batch_zip_key(claimed.tenant_id, claimed.id)
    name = batch_file_name(format_row, snapshots, languages[0] if languages else None)
    await _store(ctx, claimed, key, data, filename=f"{name}.zip")
    return _stored_batch(key, data, "application/zip", len(snapshots))


async def _chunks[T](ctx: Any, claimed: _Claimed, items: Sequence[T]) -> AsyncIterator[Sequence[T]]:
    """The items in chunks; counts one as done when the next is asked for."""
    for start in range(0, len(items), BATCH_CHUNK_SIZE):
        chunk = items[start : start + BATCH_CHUNK_SIZE]
        yield chunk
        await update_batch_progress(
            ctx.connection,
            batch_id=claimed.id,
            tenant_id=claimed.tenant_id,
            done_count=start + len(chunk),
        )


async def _notify_batch_done(ctx: Any, claimed: _Claimed, *, error: str | None) -> None:
    """Best-effort completion notice in the person's language (never fails the batch).

    Uses ``notifications.send`` only through ``ctx.features`` with
    ``fallback="skip"``: without the notifications module this is a typed
    skip; with it, a missing template or other send error is swallowed so
    a notification problem never marks a finished print failed.
    """
    try:
        if claimed.row["requested_by"] is None:
            return
        language = await reader_language(
            ctx.connection, tenant_id=claimed.tenant_id, user_id=claimed.row["requested_by"]
        )

        def text(key: str, **args: Any) -> str:
            return module_translate("printing", key, language=language, args=args)

        # A savepoint: a failing notification must not undo the finished print.
        async with ctx.connection.transaction():
            await ctx.features.call(
                "notifications.send",
                ctx.connection,
                tenant_id=claimed.tenant_id,
                template="print_batch_done",
                context={
                    "title": text(f"printing.batch.notice.{'failed' if error else 'ready'}"),
                    "message": text(f"printing.jobs.error.{error}")
                    if error
                    else text("printing.batch.ready", count=claimed.row["total"]),
                    "batch_id": str(claimed.id),
                },
                recipients=[str(claimed.row["requested_by"])],
                records=(),
                channels=["in_app"],
                link_page=MY_FILES_PAGE,
                fallback="skip",
            )
    except Exception as exc:  # noqa: BLE001 - whatever it is, the print is done
        logger.warning("batch notification skipped for %s: %s", claimed.id, error_text(exc))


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
    """End the tenant's prints that waited too long."""
    for table in (PRINT_JOB, PRINT_BATCH):
        await end_overdue(ctx.connection, table, tenant_id=UUID(str(ctx.tenant_id)))


@scheduled(
    "5-59/10 * * * *",
    name="printing.delete_leftovers",
    queue="default",
    timeout=300.0,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    # What an anonymization ended may not wait until the tenant is reopened.
    while_suspended=True,
    registry=_jobs,
    schedule_registry=_schedules,
)
async def delete_leftovers(ctx: Any) -> None:
    """Leave nothing of failed prints, nor what a print that is gone would have shown."""
    tenant_id = UUID(str(ctx.tenant_id))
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
