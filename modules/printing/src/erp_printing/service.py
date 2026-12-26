"""Print orchestration: formats, snapshots, HTML, storage, job claims.

The API and the worker share this module so both sides pin the same
semantics:

- :func:`wrap_document_html` embeds the rendered body plus header/footer
  in a full page with the ``@page`` rule from the format row.
- :func:`build_template_context` is the exact variable set a template
  sees: the permission-filtered ``doc`` snapshot, ``format`` facts,
  ``tenant`` facts, the ``theme`` brand tokens (issue #109), and nothing
  else.
- :func:`emit_render_requested` writes the transactional outbox row that
  wakes the worker (``ARCHITECTURE.md`` §13.1): the handoff goes through
  ``events.outbox`` in the same transaction as the job row — a rollback
  discards both, and the dispatcher redelivers at least once.
- :func:`claim_job` / :func:`finish_job` / :func:`fail_job` serialize the
  worker side: exactly one render per idempotent triple.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.sdk import NOW, Increment, Table, audit_table, register_document_rules, update
from erp_core.storage import S3Settings, attachment_key, get_s3_client, presigned_get_url

from erp_printing.pdf import PageOptions, PdfUnavailableError
from erp_printing.sandbox import render_html_async

__all__ = [
    "MAX_SNAPSHOT_BYTES",
    "RENDER_EVENT_TYPE",
    "PrintJobState",
    "build_template_context",
    "claim_job",
    "download_url_for_job",
    "emit_render_requested",
    "fail_job",
    "finish_job",
    "load_format_for_render",
    "load_theme_for_print",
    "page_options_from_format",
    "pdf_storage_key",
    "render_job_html",
    "resolve_print_language",
    "snapshot_company_id",
    "snapshot_size_ok",
    "theme_for_snapshot",
    "upload_pdf_bytes",
    "watermark_for_snapshot",
    "wrap_document_html",
    "wrap_list_html",
]

#: Custom outbox event that wakes the worker for a queued print job.
#: Custom events route to the ``default`` queue (§13.3); the runner
#: dedupes redeliveries by the outbox row id (``event_id``).
RENDER_EVENT_TYPE: Final[str] = "printing.render_requested"

PRINT_FORMAT: Final = Table(
    "printing.print_format",
    columns=(
        "name",
        "entity_key",
        "title",
        "template",
        "header_html",
        "footer_html",
        "header_first_page_html",
        "footer_first_page_html",
        "paper_size",
        "orientation",
        "margin_top_mm",
        "margin_bottom_mm",
        "margin_left_mm",
        "margin_right_mm",
        "custom_width_mm",
        "custom_height_mm",
        "show_page_numbers",
        "show_watermark",
        "is_default",
        "disabled",
        "is_system",
        "template_version",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
PRINT_FORMAT_VERSION: Final = Table(
    "printing.print_format_version",
    columns=(
        "name",
        "format_id",
        "version_number",
        "entity_key",
        "title",
        "template",
        "header_html",
        "footer_html",
        "header_first_page_html",
        "footer_first_page_html",
        "paper_size",
        "orientation",
        "show_page_numbers",
        "show_watermark",
        "version",
        "modified_at",
    ),
)
PRINT_JOB: Final = Table(
    "printing.print_job",
    columns=(
        "name",
        "format_id",
        "entity_key",
        "document_id",
        "document_version",
        "format_version",
        "document_snapshot",
        "status",
        "requested_by",
        "pdf_key",
        "pdf_size",
        "error",
        "finished_at",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
PRINT_LOG: Final = Table(
    "printing.print_log",
    columns=(
        "name",
        "entity_key",
        "document_id",
        "format_id",
        "format_version",
        "output_kind",
        "requested_by",
        "version",
        "modified_at",
    ),
)
# Not entities, but document-shaped: they keep the kernel's draft-only
# delete and version bump the platform triggers gave them (issue #358).
register_document_rules(PRINT_FORMAT_VERSION, lifecycle=True, version=True)
register_document_rules(PRINT_LOG, lifecycle=True, version=True)
# Template versions and the print log are history tables, not metadata
# entities: audit them explicitly, as every entity table is.
audit_table(PRINT_FORMAT_VERSION)
audit_table(PRINT_LOG)

#: Snapshots are pinned document JSON; cap them so one render request
#: cannot bloat the job row.
MAX_SNAPSHOT_BYTES: Final[int] = 256_000


def format_version_name(format_id: UUID, version: int) -> str:
    """Name of one version row: the whole id, since UUIDv7 ids start alike."""
    return f"PRINTFVER-{format_id}-v{version}"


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


def watermark_for_snapshot(snapshot: Mapping[str, Any], *, show: bool = True) -> str:
    """Draft/cancelled watermark from ``docstatus`` (slice 1, §5).

    ``docstatus`` 0 (draft) renders ``DRAFT``, 2 (cancelled) renders
    ``CANCELLED``; submitted (1) or missing renders nothing. Disabled per
    format via ``show_watermark``. The text is allowlisted here, never
    from the template, so it cannot carry markup.
    """
    if not show:
        return ""
    try:
        status = int(snapshot.get("docstatus"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if status == 0:
        return "DRAFT"
    if status == 2:
        return "CANCELLED"
    return ""


def wrap_document_html(
    body_html: str,
    *,
    header_html: str = "",
    footer_html: str = "",
    header_first_html: str = "",
    footer_first_html: str = "",
    watermark: str = "",
    options: PageOptions | None = None,
    title: str = "",
) -> str:
    """Embed a rendered body in a full page with ``@page`` geometry.

    ``header_html`` / ``footer_html`` become CSS running elements
    (``position: running(header)``), so WeasyPrint repeats them per page
    while the test double (which has no layout engine) keeps them inline
    at the top and bottom. First-page variants (``header_first_html`` /
    ``footer_first_html``) override via ``@page :first``; empty falls back
    to the running header/footer. ``watermark`` (``DRAFT``/``CANCELLED``
    from :func:`watermark_for_snapshot`) renders as a fixed translucent
    overlay. Table headers repeat (``thead``) and rows stay together
    (``break-inside: avoid``) via CSS paged media.
    """
    page = options or PageOptions()
    safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    first_css = ""
    if header_first_html or footer_first_html:
        first_css = (
            "@page :first {"
            + (" @top-center { content: element(header-first); }" if header_first_html else "")
            + (" @bottom-center { content: element(footer-first); }" if footer_first_html else "")
            + " }"
            + ".print-header-first { position: running(header-first); }"
            + ".print-footer-first { position: running(footer-first); }"
        )
    watermark_html = ""
    if watermark in ("DRAFT", "CANCELLED"):
        watermark_html = f'<div class="print-watermark" aria-hidden="true">{watermark}</div>'
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        f"<title>{safe_title}</title>"
        f"<style>{page.page_css}\n"
        "@media print { .print-header { position: running(header); }"
        " .print-footer { position: running(footer); }"
        " @page { @top-center { content: element(header); }"
        " @bottom-center { content: element(footer); } } }"
        ".print-header { position: running(header); }"
        ".print-footer { position: running(footer); }"
        f"{first_css}"
        "body { font-family: sans-serif; font-size: 11pt; color: #111; }"
        "table { border-collapse: collapse; width: 100%; }"
        "thead { display: table-header-group; }"
        "tfoot { display: table-footer-group; }"
        "tr { break-inside: avoid; }"
        ".print-watermark { position: fixed; top: 42%; left: 50%;"
        " transform: translate(-50%, -50%) rotate(-30deg);"
        " font-size: 72pt; font-weight: bold; color: rgba(180, 0, 0, 0.12);"
        " letter-spacing: 8pt; z-index: 999; pointer-events: none; }"
        "</style></head><body>"
        f'<div class="print-header">{header_html}</div>'
        + (
            f'<div class="print-header-first">{header_first_html}</div>'
            if header_first_html
            else ""
        )
        + (
            f'<div class="print-footer-first">{footer_first_html}</div>'
            if footer_first_html
            else ""
        )
        + watermark_html
        + f'<main class="print-body">{body_html}</main>'
        f'<div class="print-footer">{footer_html}</div>'
        "</body></html>"
    )


def wrap_list_html(
    rows: list[Mapping[str, Any]],
    columns: list[str],
    *,
    title: str = "",
    options: PageOptions | None = None,
) -> str:
    """Built-in list format: rows as a repeating-header table (slice 1).

    ``columns`` are visible field names (already permission-filtered by
    the list read path); values render as escaped text, never HTML, so a
    hostile value cannot break the table. Headers repeat via ``thead``
    and rows stay together via the wrapper CSS.
    """
    import html as _html

    safe_title = _html.escape(title or "List", quote=True)
    head = "".join(f"<th>{_html.escape(col, quote=True)}</th>" for col in columns)
    body_rows: list[str] = []
    for row in rows:
        cells = "".join(
            f"<td>{_html.escape(str(row.get(col, '')), quote=True)}</td>" for col in columns
        )
        body_rows.append(f"<tr>{cells}</tr>")
    table = (
        f"<h1>{safe_title}</h1><p>{len(rows)} row(s)</p>"
        f"<table><thead><tr>{head}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody></table>"
    )
    return wrap_document_html(table, options=options, title=title)


def build_template_context(
    document: Mapping[str, Any],
    *,
    format_title: str,
    entity_key: str,
    template_version: int,
    tenant_id: UUID,
    tenant_name: str,
    document_version: int = 1,
    theme: Mapping[str, Any] | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Build the exact variable set a template renders with.

    ``doc`` is the permission-filtered snapshot pinned at request time
    (field and record rules already applied by the single read path), so
    templates can never reach a field the caller could not see. ``tenant``
    carries only the id and name from ``core.tenant``. ``theme`` carries
    the tenant (or company) brand tokens from :func:`load_theme_for_print`
    — letterhead colors should come from ``theme.colors`` so print and
    screen stay consistent (issue #109); ``{}`` when the caller renders
    without a database (unit previews).
    """
    return {
        "doc": dict(document),
        "format": {
            "title": format_title,
            "entity": entity_key,
            "template_version": template_version,
        },
        "tenant": {"id": str(tenant_id), "name": tenant_name},
        "theme": dict(theme) if theme is not None else {},
        "document_version": document_version,
        # The render language controls date/number/currency filters in the
        # sandbox (issue #64); ``None`` keeps the historical English/ISO
        # output for callers that did not resolve a language.
        "locale": language,
    }


def snapshot_company_id(snapshot: Mapping[str, Any]) -> UUID | None:
    """Best-effort company for a document snapshot (issue #109).

    Letterheads render the snapshot's company layer when the document
    names one (``company_id`` or a ``company`` link UUID); anything else
    renders the tenant theme. Only plain UUID strings count, so a hostile
    snapshot value can never steer the lookup.
    """
    for key in ("company_id", "company"):
        value = snapshot.get(key)
        if isinstance(value, str) and value:
            try:
                return UUID(value)
            except ValueError:
                continue
    return None


async def load_theme_for_print(
    connection: Any, *, tenant_id: UUID, company_id: UUID | None = None
) -> dict[str, Any]:
    """Brand tokens for print templates (issue #109, §17.7).

    The shared kernel merge (company layer over tenant, graceful
    degradation) plus the effective logo as a data URI for letterheads.
    Never fails a render for a bad stored row — see
    :func:`erp_core.metadata.theme.brand_tokens` — but an unreadable
    base theme still raises, exactly like the theme API.
    """
    from erp_core.metadata.theme import (
        brand_tokens,
        fetch_brand_asset,
        fetch_theme_layers,
    )

    tenant_layer, company_layer = await fetch_theme_layers(
        connection, tenant_id=tenant_id, company_id=company_id
    )
    theme = brand_tokens(
        tenant_layer,
        company_layer,
        company_id=str(company_id) if company_id is not None else None,
    )
    logo = await fetch_brand_asset(
        connection,
        tenant_id=tenant_id,
        kind="logo",
        company_id=company_id,
    )
    theme["logo"] = (
        f"data:{logo['media_type']};base64,{base64.b64encode(logo['data']).decode('ascii')}"
        if logo is not None
        else None
    )
    return theme


async def load_format_for_render(
    connection: Any, *, tenant_id: UUID, format_id: UUID
) -> dict[str, Any]:
    """Load one format row of ``tenant_id`` for rendering.

    Raises :class:`LookupError` when the format is gone or belongs to
    another tenant (the caller maps it to 404).
    """
    row = await connection.fetchrow(
        "SELECT id, name, entity_key, title, template, header_html, footer_html,"
        " header_first_page_html, footer_first_page_html,"
        " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
        " margin_left_mm, margin_right_mm, custom_width_mm, custom_height_mm,"
        " show_page_numbers, show_watermark,"
        " is_default, disabled, is_system,"
        " template_version, version"
        " FROM printing.print_format WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        format_id,
        tenant_id,
    )
    if row is None:
        raise LookupError(f"unknown print format {format_id}")
    return dict(row)


def page_options_from_format(format_row: Mapping[str, Any]) -> PageOptions:
    """Page geometry from a format row (validated by check constraints)."""
    custom_width = format_row.get("custom_width_mm")
    custom_height = format_row.get("custom_height_mm")
    return PageOptions(
        paper_size=str(format_row.get("paper_size") or "A4"),
        orientation=str(format_row.get("orientation") or "portrait"),
        margin_top_mm=int(format_row.get("margin_top_mm") or 15),
        margin_bottom_mm=int(format_row.get("margin_bottom_mm") or 15),
        margin_left_mm=int(format_row.get("margin_left_mm") or 15),
        margin_right_mm=int(format_row.get("margin_right_mm") or 15),
        custom_width_mm=int(custom_width) if custom_width is not None else None,
        custom_height_mm=int(custom_height) if custom_height is not None else None,
        show_page_numbers=bool(format_row.get("show_page_numbers", True)),
    )


async def theme_for_snapshot(
    connection: Any,
    tenant_id: UUID,
    snapshot: Mapping[str, Any],
    cache: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Brand theme for one snapshot, memoized per company (issue #109).

    Batch renders pin many documents; without the cache every body would
    repeat the layer + asset reads and the logo base64. The cache maps
    the company id (or "" for the tenant theme) to the loaded theme, so
    a mixed-company batch reads each scope once.
    """
    company_id = snapshot_company_id(snapshot)
    key = str(company_id) if company_id is not None else ""
    if key not in cache:
        cache[key] = await load_theme_for_print(
            connection, tenant_id=tenant_id, company_id=company_id
        )
    return cache[key]


async def resolve_print_language(
    connection: Any, *, tenant_id: UUID, document: Mapping[str, Any]
) -> str | None:
    """Document -> company -> tenant language, or ``None`` for the old English output."""
    from erp_core.countries import first_company_locale

    raw_document = document.get("language")
    if isinstance(raw_document, str) and raw_document.strip():
        language = raw_document.strip()
    else:
        _country, company_language = await first_company_locale(connection, tenant_id=tenant_id)
        tenant_default = await connection.fetchval(
            "SELECT default_language FROM core.tenant WHERE id = $1", tenant_id
        )
        language = str(company_language or tenant_default or "en")
    # English is the source: keep the historical ISO/English print output
    # unless a document explicitly asks for another language.
    return None if language.split("-", 1)[0].lower() == "en" else language


async def render_job_html(
    format_row: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    tenant_id: UUID,
    tenant_name: str,
    document_version: int = 1,
    timeout: float | None = None,
    theme: Mapping[str, Any] | None,
    language: str | None = None,
) -> str:
    """Render a pinned snapshot through the format into a full HTML page.

    ``theme`` is explicit (issue #109): callers with a database load it
    with :func:`load_theme_for_print` (memoized per company inside
    batches); unit previews pass ``None`` and ``theme`` renders as
    ``{}``.
    """
    from erp_printing.sandbox import RENDER_TIMEOUT_SECONDS

    context = build_template_context(
        snapshot,
        format_title=str(format_row.get("title") or ""),
        entity_key=str(format_row.get("entity_key") or ""),
        template_version=int(format_row.get("template_version") or 1),
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        document_version=document_version,
        theme=theme,
        language=language,
    )
    kwargs: dict[str, Any] = {}
    if timeout is not None:
        kwargs["timeout"] = timeout
    else:
        kwargs["timeout"] = RENDER_TIMEOUT_SECONDS
    body = await render_html_async(str(format_row.get("template") or ""), context, **kwargs)
    header_source = str(format_row.get("header_html") or "")
    footer_source = str(format_row.get("footer_html") or "")
    header_first_source = str(format_row.get("header_first_page_html") or "")
    footer_first_source = str(format_row.get("footer_first_page_html") or "")
    header = await render_html_async(header_source, context, **kwargs) if header_source else ""
    footer = await render_html_async(footer_source, context, **kwargs) if footer_source else ""
    header_first = (
        await render_html_async(header_first_source, context, **kwargs)
        if header_first_source
        else ""
    )
    footer_first = (
        await render_html_async(footer_first_source, context, **kwargs)
        if footer_first_source
        else ""
    )
    watermark = watermark_for_snapshot(snapshot, show=bool(format_row.get("show_watermark", True)))
    return wrap_document_html(
        body,
        header_html=header,
        footer_html=footer,
        header_first_html=header_first,
        footer_first_html=footer_first,
        watermark=watermark,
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
    client.put_object(Bucket=settings.bucket, Key=key, Body=pdf, ContentType=content_type)


def download_url_for_job(settings: S3Settings, key: str, *, expires_in: int = 3600) -> str:
    """Presigned GET URL for a finished PDF (the API returns it, never bytes)."""
    client = get_s3_client(settings)
    return presigned_get_url(client, settings.bucket, key, expires_in=expires_in)


async def emit_render_requested(connection: Any, *, tenant_id: UUID, job_id: UUID) -> UUID:
    """Emit the wake-up event for a queued print job (same transaction).

    The row lands in ``events.outbox`` next to the job row: commit makes
    both visible, rollback discards both. Returns the outbox row id (the
    runner's ``event_id`` for idempotent redelivery).
    """
    from erp_core.outbox import emit_event

    return await emit_event(
        connection,
        tenant_id=tenant_id,
        event_type=RENDER_EVENT_TYPE,
        payload={"job_id": str(job_id)},
        entity_key="printing.PrintJob",
        document_id=job_id,
    )


async def claim_job(connection: Any, *, job_id: UUID, tenant_id: UUID) -> PrintJobState | None:
    """Claim a queued job for rendering (``queued`` -> ``rendering``).

    Returns ``None`` when another worker already claimed, rendered, or
    failed it, so redelivered messages never render twice.
    """
    row = await update(
        connection,
        PRINT_JOB,
        job_id,
        {"status": "rendering", "modified_at": NOW},
        where={"status": "queued", "deleted_at": None},
        tenant_id=tenant_id,
    )
    if row is None:
        return None
    # asyncpg delivers jsonb as text (like ``meta`` rows in the compiler):
    # coerce before handing the snapshot to the template.
    raw_snapshot = row["document_snapshot"]
    if isinstance(raw_snapshot, str):
        try:
            snapshot: dict[str, Any] = json.loads(raw_snapshot)
        except json.JSONDecodeError:
            snapshot = {}
    elif isinstance(raw_snapshot, dict):
        snapshot = dict(raw_snapshot)
    else:
        snapshot = {}
    return PrintJobState(
        id=row["id"],
        tenant_id=row["tenant_id"],
        status=row["status"],
        format_id=row["format_id"],
        entity_key=row["entity_key"],
        document_id=row["document_id"],
        document_version=row["document_version"] or 1,
        format_version=row["format_version"] or 1,
        snapshot=snapshot,
        requested_by=row["requested_by"],
    )


async def finish_job(
    connection: Any, *, job_id: UUID, tenant_id: UUID, pdf_key: str, pdf_size: int
) -> None:
    """Mark a claimed job done with its stored file."""
    await update(
        connection,
        PRINT_JOB,
        job_id,
        {
            "status": "done",
            "pdf_key": pdf_key,
            "pdf_size": pdf_size,
            "finished_at": NOW,
            "modified_at": NOW,
            "version": Increment(1),
        },
        where={"status": "rendering"},
        tenant_id=tenant_id,
    )


async def fail_job(connection: Any, *, job_id: UUID, tenant_id: UUID, error: str) -> None:
    """Mark a claimed job failed with the (truncated) render error."""
    await update(
        connection,
        PRINT_JOB,
        job_id,
        {
            "status": "failed",
            "error": error[:2000],
            "finished_at": NOW,
            "modified_at": NOW,
            "version": Increment(1),
        },
        where={"status": "rendering"},
        tenant_id=tenant_id,
    )


def snapshot_size_ok(snapshot: Mapping[str, Any]) -> bool:
    """Whether a pinned snapshot fits the job row cap."""
    try:
        return len(json.dumps(snapshot, default=str)) <= MAX_SNAPSHOT_BYTES
    except (TypeError, ValueError):
        return False
