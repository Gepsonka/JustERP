"""Print orchestration: formats, snapshots, HTML, storage, job claims.

The API and the worker share this module so both sides pin the same
semantics:

- :func:`wrap_document_html` embeds the rendered body plus header/footer
  in a full page with the ``@page`` rule from the format row.
- :func:`build_template_context` is the exact variable set a template
  sees: the permission-filtered ``doc`` snapshot, ``format`` facts,
  ``tenant`` facts, and nothing else.
- :func:`enqueue_render_job` writes the pgmq message the worker runner
  understands (``{"handler", "tenant_id", "payload", "attempts"}`` on the
  ``long`` queue), mirroring ``erp_worker.runner.enqueue_job`` without
  importing the worker package (the API image never depends on it).
- :func:`claim_job` / :func:`finish_job` / :func:`fail_job` serialize the
  worker side: exactly one render per idempotent triple.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Final, Mapping
from uuid import UUID

from erp_core.storage import S3Settings, attachment_key, get_s3_client, presigned_get_url

from erp_printing.pdf import PageOptions, PdfRenderer, PdfUnavailableError, get_pdf_renderer
from erp_printing.sandbox import render_html_async

__all__ = [
    "MAX_SNAPSHOT_BYTES",
    "PDF_QUEUE",
    "RENDER_JOB_NAME",
    "EnqueueResult",
    "PrintJobState",
    "build_template_context",
    "claim_job",
    "download_url_for_job",
    "enqueue_render_job",
    "fail_job",
    "finish_job",
    "load_format_for_render",
    "page_options_from_format",
    "pdf_storage_key",
    "render_job_html",
    "snapshot_size_ok",
    "upload_pdf_bytes",
    "wrap_document_html",
]

#: Queue for PDF renders: slow work stays off the request queues (§13.3).
PDF_QUEUE: Final[str] = "long"

#: Job name the worker registers (module namespaced, §13.3).
RENDER_JOB_NAME: Final[str] = "printing.render_pdf"

#: Snapshots are pinned document JSON; cap them so one render request
#: cannot bloat the job row.
MAX_SNAPSHOT_BYTES: Final[int] = 256_000


@dataclass(frozen=True, slots=True)
class PrintJobState:
    """One ``printing.print_job`` row as the worker sees it."""

    id: UUID
    tenant_id: UUID
    status: str
    format_id: UUID
    entity_key: str
    document_id: UUID
    document_version: int
    format_version: int
    snapshot: dict[str, Any]
    requested_by: UUID | None


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    """What ``pgmq.send`` returned for the render message."""

    pgmq_msg_id: int


def wrap_document_html(
    body_html: str,
    *,
    header_html: str = "",
    footer_html: str = "",
    options: PageOptions | None = None,
    title: str = "",
) -> str:
    """Embed a rendered body in a full page with ``@page`` geometry.

    ``header_html`` / ``footer_html`` become CSS running elements
    (``position: running(header)``), so WeasyPrint repeats them per page
    while the test double (which has no layout engine) keeps them inline
    at the top and bottom.
    """
    page = options or PageOptions()
    safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<title>{safe_title}</title>"
        f"<style>{page.page_css}\n"
        "@media print { .print-header { position: running(header); }"
        " .print-footer { position: running(footer); }"
        " @page { @top-center { content: element(header); }"
        " @bottom-center { content: element(footer); } } }"
        ".print-header { position: running(header); }"
        ".print-footer { position: running(footer); }"
        "body { font-family: sans-serif; font-size: 11pt; color: #111; }"
        "table { border-collapse: collapse; width: 100%; }"
        "th, td { border: 1px solid #999; padding: 4px 6px; text-align: left; }"
        "</style></head><body>"
        f'<div class="print-header">{header_html}</div>'
        f'<main class="print-body">{body_html}</main>'
        f'<div class="print-footer">{footer_html}</div>'
        "</body></html>"
    )


def build_template_context(
    document: Mapping[str, Any],
    *,
    format_title: str,
    entity_key: str,
    template_version: int,
    tenant_id: UUID,
    tenant_name: str,
    document_version: int = 1,
) -> dict[str, Any]:
    """Build the exact variable set a template renders with.

    ``doc`` is the permission-filtered snapshot pinned at request time
    (field and record rules already applied by the single read path), so
    templates can never reach a field the caller could not see. ``tenant``
    carries only the id and name from ``core.tenant``.
    """
    return {
        "doc": dict(document),
        "format": {
            "title": format_title,
            "entity": entity_key,
            "template_version": template_version,
        },
        "tenant": {"id": str(tenant_id), "name": tenant_name},
        "document_version": document_version,
    }


async def load_format_for_render(
    connection: Any, *, tenant_id: UUID, format_id: UUID
) -> dict[str, Any]:
    """Load a format row for rendering (RLS scopes it to the tenant).

    Raises :class:`LookupError` when the format is gone or belongs to
    another tenant (the caller maps it to 404).
    """
    row = await connection.fetchrow(
        "SELECT id, entity_key, title, template, header_html, footer_html,"
        " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
        " margin_left_mm, margin_right_mm, is_default, disabled, is_system,"
        " template_version, version"
        " FROM printing.print_format WHERE id = $1 AND deleted_at IS NULL",
        format_id,
    )
    if row is None:
        raise LookupError(f"unknown print format {format_id}")
    return dict(row)


def page_options_from_format(format_row: Mapping[str, Any]) -> PageOptions:
    """Page geometry from a format row (validated by check constraints)."""
    return PageOptions(
        paper_size=str(format_row.get("paper_size") or "A4"),
        orientation=str(format_row.get("orientation") or "portrait"),
        margin_top_mm=int(format_row.get("margin_top_mm") or 15),
        margin_bottom_mm=int(format_row.get("margin_bottom_mm") or 15),
        margin_left_mm=int(format_row.get("margin_left_mm") or 15),
        margin_right_mm=int(format_row.get("margin_right_mm") or 15),
    )


async def render_job_html(
    format_row: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    tenant_id: UUID,
    tenant_name: str,
    document_version: int = 1,
    timeout: float | None = None,
) -> str:
    """Render a pinned snapshot through the format into a full HTML page."""
    from erp_printing.sandbox import RENDER_TIMEOUT_SECONDS

    context = build_template_context(
        snapshot,
        format_title=str(format_row.get("title") or ""),
        entity_key=str(format_row.get("entity_key") or ""),
        template_version=int(format_row.get("template_version") or 1),
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        document_version=document_version,
    )
    kwargs: dict[str, Any] = {}
    if timeout is not None:
        kwargs["timeout"] = timeout
    else:
        kwargs["timeout"] = RENDER_TIMEOUT_SECONDS
    body = await render_html_async(str(format_row.get("template") or ""), context, **kwargs)
    header_source = str(format_row.get("header_html") or "")
    footer_source = str(format_row.get("footer_html") or "")
    header = await render_html_async(header_source, context, **kwargs) if header_source else ""
    footer = await render_html_async(footer_source, context, **kwargs) if footer_source else ""
    return wrap_document_html(
        body,
        header_html=header,
        footer_html=footer,
        options=page_options_from_format(format_row),
        title=str(format_row.get("title") or ""),
    )


def pdf_storage_key(tenant_id: UUID, job_id: UUID) -> str:
    """Tenant-namespaced object key for a finished PDF (§20 storage layer)."""
    return attachment_key(str(tenant_id), "printing", str(job_id), "document.pdf")


def upload_pdf_bytes(
    settings: S3Settings,
    key: str,
    pdf: bytes,
    *,
    content_type: str = "application/pdf",
) -> None:
    """PUT finished PDF bytes to the configured S3 endpoint."""
    if not settings.endpoint_url or not settings.bucket:
        raise PdfUnavailableError(
            "PDF storage is not configured (S3_ENDPOINT_URL/S3_BUCKET are empty):"
            " the render cannot be stored."
        )
    client = get_s3_client(settings)
    client.put_object(
        Bucket=settings.bucket, Key=key, Body=pdf, ContentType=content_type
    )


def download_url_for_job(
    settings: S3Settings, key: str, *, expires_in: int = 3600
) -> str:
    """Presigned GET URL for a finished PDF (the API returns it, never bytes)."""
    client = get_s3_client(settings)
    return presigned_get_url(client, settings.bucket, key, expires_in=expires_in)


async def enqueue_render_job(
    connection: Any, *, tenant_id: UUID, job_id: UUID, delay_seconds: int = 0
) -> EnqueueResult:
    """Enqueue ``printing.render_pdf`` for ``job_id`` on the ``long`` queue.

    Same body shape as ``erp_worker.runner.enqueue_job`` (which lives in
    the worker package the API never imports): the runner calls
    ``render_pdf(ctx, job_id=...)`` inside the job's tenant context.
    """
    body = {
        "handler": RENDER_JOB_NAME,
        "tenant_id": str(tenant_id),
        "payload": {"args": [], "kwargs": {"job_id": str(job_id)}},
        "attempts": 0,
    }
    msg_id = await connection.fetchval(
        "SELECT pgmq.send($1::text, $2::jsonb, $3::integer)",
        PDF_QUEUE,
        json.dumps(body),
        delay_seconds,
    )
    if msg_id is None:
        raise RuntimeError(f"pgmq.send returned no message id for print job {job_id}")
    return EnqueueResult(pgmq_msg_id=int(msg_id))


async def claim_job(connection: Any, *, job_id: UUID, tenant_id: UUID) -> PrintJobState | None:
    """Claim a queued job for rendering (``queued`` -> ``rendering``).

    Returns ``None`` when another worker already claimed, rendered, or
    failed it, so redelivered messages never render twice.
    """
    row = await connection.fetchrow(
        "UPDATE printing.print_job SET status = 'rendering', modified_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status = 'queued' AND deleted_at IS NULL"
        " RETURNING id, tenant_id, status, format_id, entity_key, document_id,"
        " document_version, format_version, document_snapshot, requested_by",
        job_id,
        tenant_id,
    )
    if row is None:
        return None
    snapshot = row["document_snapshot"]
    return PrintJobState(
        id=row["id"],
        tenant_id=row["tenant_id"],
        status=row["status"],
        format_id=row["format_id"],
        entity_key=row["entity_key"],
        document_id=row["document_id"],
        document_version=row["document_version"] or 1,
        format_version=row["format_version"] or 1,
        snapshot=dict(snapshot) if isinstance(snapshot, dict) else {},
        requested_by=row["requested_by"],
    )


async def finish_job(
    connection: Any, *, job_id: UUID, tenant_id: UUID, pdf_key: str, pdf_size: int
) -> None:
    """Mark a claimed job done with its stored file."""
    await connection.execute(
        "UPDATE printing.print_job SET status = 'done', pdf_key = $3, pdf_size = $4,"
        " finished_at = now(), modified_at = now(), version = version + 1"
        " WHERE id = $1 AND tenant_id = $2 AND status = 'rendering'",
        job_id,
        tenant_id,
        pdf_key,
        pdf_size,
    )


async def fail_job(connection: Any, *, job_id: UUID, tenant_id: UUID, error: str) -> None:
    """Mark a claimed job failed with the (truncated) render error."""
    await connection.execute(
        "UPDATE printing.print_job SET status = 'failed', error = $3,"
        " finished_at = now(), modified_at = now(), version = version + 1"
        " WHERE id = $1 AND tenant_id = $2 AND status = 'rendering'",
        job_id,
        tenant_id,
        error[:2000],
    )


def snapshot_size_ok(snapshot: Mapping[str, Any]) -> bool:
    """Whether a pinned snapshot fits the job row cap."""
    try:
        return len(json.dumps(snapshot, default=str)) <= MAX_SNAPSHOT_BYTES
    except (TypeError, ValueError):
        return False
