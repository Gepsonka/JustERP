"""Print orchestration: formats, snapshots, HTML and the wake-up event.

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

How a print waits and ends is in :mod:`erp_printing.prints`, how formats keep
their versions in :mod:`erp_printing.formats`, where files are stored in
:mod:`erp_printing.files`.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Collection, Mapping
from dataclasses import replace
from html import escape
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.child_process import ChildCaller
from erp_core.custom_entities.applied import entity_facts
from erp_core.sdk import Table, audit_table, register_document_rules

from erp_printing.layout import DOCUMENT_CSS, print_texts
from erp_printing.pdf import PageOptions
from erp_printing.sandbox import RENDER_TIMEOUT_SECONDS, render_parts_async

__all__ = [
    "MAX_REQUEST_BYTES",
    "MAX_SNAPSHOT_BYTES",
    "RENDER_EVENT_TYPE",
    "TEMPLATE_PARTS",
    "build_template_context",
    "check_size",
    "emit_render_requested",
    "load_format_for_render",
    "load_theme_for_print",
    "page_options_from_format",
    "render_format_page",
    "render_job_html",
    "resolve_print_language",
    "snapshot_company_id",
    "theme_for_snapshot",
    "too_large_together",
    "watermark_for_snapshot",
    "with_entity_facts",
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
        "shipped_key",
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
        "margin_top_mm",
        "margin_bottom_mm",
        "margin_left_mm",
        "margin_right_mm",
        "custom_width_mm",
        "custom_height_mm",
        "show_page_numbers",
        "show_watermark",
        "version",
        "modified_at",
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

#: The columns of a format that hold a template.
TEMPLATE_PARTS: Final = (
    "template",
    "header_html",
    "footer_html",
    "header_first_page_html",
    "footer_first_page_html",
)

#: What one document may be as JSON; a line of an invoice takes about 800 bytes.
#: The page of a larger one would pass the limit of the sandbox.
MAX_SNAPSHOT_BYTES: Final[int] = 2_000_000
#: The same for all documents of a request together, which wait in one row.
MAX_REQUEST_BYTES: Final[int] = 100_000_000


def watermark_for_snapshot(
    snapshot: Mapping[str, Any], *, show: bool = True, submittable: bool = True
) -> str:
    """Draft/cancelled watermark from ``docstatus`` (slice 1, §5).

    ``docstatus`` 0 (draft) renders ``DRAFT``, 2 (cancelled) renders
    ``CANCELLED``; submitted (1) or missing renders nothing. A document
    nobody can submit, such as a customer, is no draft. Disabled per
    format via ``show_watermark``. The page shows the word in the language
    of the document (:func:`_watermark_text`), never one of the template.
    """
    if not show:
        return ""
    try:
        status = int(snapshot.get("docstatus"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if status == 0 and submittable:
        return "DRAFT"
    if status == 2:
        return "CANCELLED"
    return ""


def _watermark_text(format_row: Mapping[str, Any], context: Mapping[str, Any]) -> str:
    """What stands across the pages of a document, in its language; usually nothing."""
    mark = watermark_for_snapshot(
        context["doc"],
        show=bool(format_row.get("show_watermark", True)),
        submittable=bool(format_row.get("is_submittable", True)),
    )
    return str(context["texts"].get(mark.lower(), mark)) if mark else ""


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
    to the running header/footer. ``watermark`` (a word such as ``DRAFT``)
    renders as a fixed translucent overlay. Table headers repeat (``thead``) and rows stay together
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
    if watermark:
        watermark_html = (
            f'<div class="print-watermark" aria-hidden="true">{escape(watermark)}</div>'
        )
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
        # Browsers have no running elements and show the footer where it stands.
        # WeasyPrint skips the rule.
        "@supports (display: flex) { body { display: flex; flex-direction: column; }"
        " .print-footer, .print-footer-first { order: 1; } }"
        f"{DOCUMENT_CSS}"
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
        # Before the body, or only its last page would have it.
        + f'<div class="print-footer">{footer_html}</div>'
        + watermark_html
        + f'<main class="print-body">{body_html}</main></body></html>'
    )


def wrap_list_html(
    rows: list[Mapping[str, Any]],
    columns: list[str],
    *,
    title: str = "",
    options: PageOptions | None = None,
    titles: Mapping[str, str] | None = None,
    links: Collection[str] = (),
) -> str:
    """Built-in list format: rows as a repeating-header table (slice 1).

    ``columns`` are visible field names (already permission-filtered by
    the list read path); values render as escaped text, never HTML, so a
    hostile value cannot break the table. The columns in ``links`` show the
    ``titles`` of the linked records. Headers repeat via ``thead``
    and rows stay together via the wrapper CSS.
    """
    import html as _html

    safe_title = _html.escape(title or "List", quote=True)
    known = titles or {}

    def text(row: Mapping[str, Any], column: str) -> str:
        value = row.get(column)
        if column in links:
            value = known.get(str(value))
        return "" if value is None else _html.escape(str(value), quote=True)

    head = "".join(f"<th>{_html.escape(col, quote=True)}</th>" for col in columns)
    body_rows: list[str] = []
    for row in rows:
        cells = "".join(f"<td>{text(row, col)}</td>" for col in columns)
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
    titles: Mapping[str, str] | None = None,
    submittable: bool = False,
) -> dict[str, Any]:
    """Build the exact variable set a template renders with.

    ``doc`` is the permission-filtered snapshot pinned at request time
    (field and record rules already applied by the single read path), so
    templates can never reach a field the caller could not see. ``tenant``
    carries only the id and name from ``core.tenant``. ``theme`` carries
    the tenant (or company) brand tokens from :func:`load_theme_for_print`
    — letterhead colors should come from ``theme.colors`` so print and
    screen stay consistent (issue #109); ``{}`` when the caller renders
    without a database (unit previews). ``texts`` are the texts of
    :func:`~erp_printing.layout.print_texts` in ``language``. ``titles`` are
    those of the linked records by id (:mod:`erp_printing.links`).
    ``submittable`` says whether a document of this type can be a draft.
    """
    return {
        "doc": dict(document),
        "format": {
            "title": format_title,
            "entity": entity_key,
            "template_version": template_version,
            "submittable": submittable,
        },
        "tenant": {"id": str(tenant_id), "name": tenant_name},
        "theme": dict(theme) if theme is not None else {},
        "texts": print_texts(entity_key, language),
        "titles": dict(titles or {}),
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
    return await with_entity_facts(connection, row, tenant_id=tenant_id)


async def with_entity_facts(
    connection: Any, format_row: Mapping[str, Any], *, tenant_id: UUID
) -> dict[str, Any]:
    """A format with ``is_submittable`` and ``entity_label`` of what it prints."""
    key = str(format_row["entity_key"])
    facts = (await entity_facts(connection, tenant_id=tenant_id, keys=[key])).get(key)
    return {
        **format_row,
        # An entity that is gone counts as one with drafts, so its print says so.
        "is_submittable": facts is None or facts.is_submittable,
        "entity_label": None if facts is None else facts.label,
    }


def _margin(format_row: Mapping[str, Any], name: str) -> int:
    """A margin in mm; 0 is one, only a missing one falls back to 15."""
    value = format_row.get(name)
    return 15 if value is None else int(value)


def page_options_from_format(format_row: Mapping[str, Any]) -> PageOptions:
    """Page geometry from a format row (validated by check constraints)."""
    custom_width = format_row.get("custom_width_mm")
    custom_height = format_row.get("custom_height_mm")
    return PageOptions(
        paper_size=str(format_row.get("paper_size") or "A4"),
        orientation=str(format_row.get("orientation") or "portrait"),
        margin_top_mm=_margin(format_row, "margin_top_mm"),
        margin_bottom_mm=_margin(format_row, "margin_bottom_mm"),
        margin_left_mm=_margin(format_row, "margin_left_mm"),
        margin_right_mm=_margin(format_row, "margin_right_mm"),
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


async def render_format_page(
    format_row: Mapping[str, Any],
    context: Mapping[str, Any],
    *,
    caller: ChildCaller,
    timeout: float = RENDER_TIMEOUT_SECONDS,
) -> str:
    """The full HTML page of a format for one document.

    ``context`` comes from :func:`build_template_context`.
    """
    parts = {part: str(format_row.get(part) or "") for part in TEMPLATE_PARTS}
    filled = [part for part, source in parts.items() if source]
    if filled:
        # Together: starting a process for each part would take most of the time.
        rendered = await render_parts_async(
            [parts[part] for part in filled], context, caller=caller, timeout=timeout
        )
        parts.update(zip(filled, rendered, strict=True))
    return wrap_document_html(
        parts["template"],
        header_html=parts["header_html"],
        footer_html=parts["footer_html"],
        header_first_html=parts["header_first_page_html"],
        footer_first_html=parts["footer_first_page_html"],
        watermark=_watermark_text(format_row, context),
        options=replace(
            page_options_from_format(format_row), page_number_text=context["texts"]["page_of"]
        ),
        title=str(format_row.get("title") or ""),
    )


async def render_job_html(
    format_row: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    tenant_id: UUID,
    tenant_name: str,
    caller: ChildCaller,
    document_version: int = 1,
    timeout: float = RENDER_TIMEOUT_SECONDS,
    theme: Mapping[str, Any] | None,
    language: str | None = None,
    titles: Mapping[str, str] | None = None,
) -> str:
    """Render a pinned snapshot through the format into a full HTML page.

    ``theme`` is explicit (issue #109): callers with a database load it
    with :func:`load_theme_for_print` (memoized per company inside
    batches); unit previews pass ``None`` and ``theme`` renders as
    ``{}``.
    """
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
        titles=titles,
        submittable=bool(format_row.get("is_submittable", True)),
    )
    return await render_format_page(format_row, context, caller=caller, timeout=timeout)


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


def check_size(document: Mapping[str, Any], *, before: int = 0) -> int:
    """Refuse what is too large to print, before anything waits for the worker.

    ``before`` is the size of the documents read so far in the same request.
    Returns it with this one, so that a request stops at the first too much.
    """
    size = len(json.dumps(document, default=str))
    if size > MAX_SNAPSHOT_BYTES:
        name = str(document.get("name") or "")
        raise errors.ValidationError(
            f"{name} has too many lines to print. Split it into smaller documents.",
            code="printing.error.document_too_large",
            params={"name": name},
        )
    if before + size > MAX_REQUEST_BYTES:
        raise too_large_together()
    return before + size


def too_large_together() -> errors.ValidationError:
    """The answer to a request for more than ``MAX_REQUEST_BYTES`` of documents."""
    return errors.ValidationError(
        "These documents are too large to print together. Select fewer.",
        code="printing.error.request_too_large",
    )
