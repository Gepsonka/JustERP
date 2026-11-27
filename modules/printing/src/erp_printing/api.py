"""Printing module API routers: ``/api/v1/m/printing/...`` (issue #51).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/printing`` with the router-level auth, tenant, rate-limit and
enablement guard, so the routes below only declare their own grants
(``ARCHITECTURE.md`` §9.4, §10.6).

Format management is Tenant Admin work (``write`` on
``printing.PrintFormat``); members read. Rendering a document needs the
document's own ``read`` and ``print`` grants — record rules and field
permissions apply through the single read path (:func:`read_document`),
so a hidden or foreign-tenant document reads as 404, and the pinned
snapshot contains exactly what the caller was allowed to see. Module
formats (``is_system``) follow the customization layering rule: disable
or copy, never delete.

Slice 1 (issue #91) adds: immutable format versions (every save pins a
row; jobs record the version), a print log (who rendered what, as which
kind), a browser-print HTML path, list prints (the current list view as
a table through a built-in format), and batch prints (many documents to
one PDF or a ZIP) as worker jobs with progress.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.compiled import EngineHandle, _bundle_for, _ensure_any_grant
from erp_api.resource.read import list_documents, read_document
from erp_core import errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import require_permission
from erp_core.storage import s3_settings_from_env
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from erp_printing.batches import (
    MAX_BATCH_DOCUMENTS,
    MAX_LIST_ROWS,
    download_url_for_batch,
    emit_batch_requested,
)
from erp_printing.sandbox import (
    MAX_TEMPLATE_SIZE,
    PrintTemplateError,
    render_html_async,
    validate_templates_async,
)
from erp_printing.sanitize import PREVIEW_CSP, sanitize_preview_html
from erp_printing.service import (
    MAX_SNAPSHOT_BYTES,
    build_template_context,
    download_url_for_job,
    emit_render_requested,
    load_format_for_render,
    load_theme_for_print,
    page_options_from_format,
    snapshot_company_id,
    snapshot_size_ok,
    watermark_for_snapshot,
    wrap_document_html,
)

__all__ = ["router"]

FORMAT = "printing.PrintFormat"
JOB = "printing.PrintJob"

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

ReadFormat = Annotated[RequestContext, Depends(require_permission(FORMAT, "read"))]
WriteFormat = Annotated[RequestContext, Depends(require_permission(FORMAT, "write"))]
DeleteFormat = Annotated[RequestContext, Depends(require_permission(FORMAT, "delete"))]
ReadJob = Annotated[RequestContext, Depends(require_permission(JOB, "read"))]


async def _require_render_available(tx: TransactionContext) -> None:
    """Raise 503 with the computed reason when ``printing.render`` is off.

    The feature probe imports the configured backend: without Pango or
    WeasyPrint it returns the backend's actionable message, without S3 it
    reports the missing storage. Surfacing ``status.reason`` names the
    actual cause so a bare-metal install degrades with a clear message.
    A final ``get_pdf_renderer()`` call guards the render itself in case
    the backend broke after the status was computed.
    """
    from erp_printing.pdf import PdfUnavailableError, get_pdf_renderer

    status = await tx.features.status("printing.render")
    if not status.available:
        raise errors.FeatureUnavailable(
            f"PDF rendering is unavailable: {status.reason}",
            feature="printing.render",
            provider="printing",
            reason=status.reason,
        )
    try:
        get_pdf_renderer()
    except PdfUnavailableError as exc:
        raise errors.FeatureUnavailable(
            f"PDF rendering is unavailable: {exc}",
            feature="printing.render",
            provider="printing",
            reason=str(exc),
        ) from exc


router = APIRouter()


# --------------------------------------------------------------------------
# Shapes
# --------------------------------------------------------------------------


class PrintFormatOut(BaseModel):
    """One print format row as the API serves it."""

    id: UUID
    name: str
    entity_key: str = Field(alias="entity")
    title: str
    template: str
    header_html: str
    footer_html: str
    header_first_page_html: str = ""
    footer_first_page_html: str = ""
    paper_size: str
    orientation: str
    margin_top_mm: int
    margin_bottom_mm: int
    margin_left_mm: int
    margin_right_mm: int
    custom_width_mm: int | None = None
    custom_height_mm: int | None = None
    show_page_numbers: bool = True
    show_watermark: bool = True
    is_default: bool
    disabled: bool
    is_system: bool
    template_version: int


class PrintFormatCreate(BaseModel):
    """Create a tenant print format (module formats cannot be created)."""

    entity: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=1, max_length=200)
    template: str = Field(min_length=1, max_length=MAX_TEMPLATE_SIZE)
    header_html: str = Field(default="", max_length=100_000)
    footer_html: str = Field(default="", max_length=100_000)
    header_first_page_html: str = Field(default="", max_length=100_000)
    footer_first_page_html: str = Field(default="", max_length=100_000)
    paper_size: str = Field(default="A4")
    orientation: str = Field(default="portrait")
    margin_top_mm: int = Field(default=15, ge=0, le=100)
    margin_bottom_mm: int = Field(default=15, ge=0, le=100)
    margin_left_mm: int = Field(default=15, ge=0, le=100)
    margin_right_mm: int = Field(default=15, ge=0, le=100)
    custom_width_mm: int | None = Field(default=None, ge=50, le=2000)
    custom_height_mm: int | None = Field(default=None, ge=50, le=2000)
    show_page_numbers: bool = True
    show_watermark: bool = True
    is_default: bool = False
    disabled: bool = False


class PrintFormatUpdate(BaseModel):
    """Patch a format; template edits bump ``template_version``."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    template: str | None = Field(default=None, min_length=1, max_length=MAX_TEMPLATE_SIZE)
    header_html: str | None = Field(default=None, max_length=100_000)
    footer_html: str | None = Field(default=None, max_length=100_000)
    header_first_page_html: str | None = Field(default=None, max_length=100_000)
    footer_first_page_html: str | None = Field(default=None, max_length=100_000)
    paper_size: str | None = None
    orientation: str | None = None
    margin_top_mm: int | None = Field(default=None, ge=0, le=100)
    margin_bottom_mm: int | None = Field(default=None, ge=0, le=100)
    margin_left_mm: int | None = Field(default=None, ge=0, le=100)
    margin_right_mm: int | None = Field(default=None, ge=0, le=100)
    custom_width_mm: int | None = Field(default=None, ge=50, le=2000)
    custom_height_mm: int | None = Field(default=None, ge=50, le=2000)
    show_page_numbers: bool | None = None
    show_watermark: bool | None = None
    is_default: bool | None = None
    disabled: bool | None = None


class PreviewRequest(BaseModel):
    """Preview a format: real document or generated sample data."""

    entity: str = Field(min_length=1, max_length=300)
    document_id: UUID | None = None
    sample: bool = False


class PreviewResponse(BaseModel):
    """Sanitised HTML for the editor's sandboxed iframe, plus its CSP."""

    html: str
    content_security_policy: str = PREVIEW_CSP


class RenderRequest(BaseModel):
    """Render a document to PDF through a format (enqueues the worker job)."""

    entity: str = Field(min_length=1, max_length=300)
    document_id: UUID


class JobOut(BaseModel):
    """One print job: status now, presigned download when done."""

    job_id: UUID
    status: str
    entity: str
    document_id: UUID
    format_id: UUID
    format_version: int
    document_version: int
    error: str | None = None
    download_url: str | None = None
    pdf_size: int | None = None


class FieldInfo(BaseModel):
    """One template variable from the entity's compiled fields."""

    name: str
    label: str
    type: str


class FormatVersionOut(BaseModel):
    """One immutable format version (every save pins a row)."""

    version: int
    title: str
    template: str
    header_html: str
    footer_html: str
    paper_size: str
    orientation: str
    created_at: datetime | None = None


class RestoreRequest(BaseModel):
    """Restore a version as a new version (never mutates history)."""

    version: int = Field(ge=1)


class PrintLogOut(BaseModel):
    """One print log row: who rendered what, as which kind."""

    id: UUID
    entity: str
    document_id: UUID | None = None
    format_id: UUID | None = None
    format_version: int
    output_kind: str
    requested_by: UUID | None = None
    created_at: datetime | None = None


class HtmlResponse(BaseModel):
    """Full printable HTML for browser printing (logged as ``html``)."""

    html: str
    content_security_policy: str = PREVIEW_CSP


class BatchRenderRequest(BaseModel):
    """Batch print many documents (one PDF or a ZIP, as a worker job)."""

    entity: str = Field(min_length=1, max_length=300)
    document_ids: list[UUID] = Field(min_length=1, max_length=2000)
    mode: str = Field(default="combined")


class ListRenderRequest(BaseModel):
    """Print the current list view as a table (built-in list format)."""

    entity: str = Field(min_length=1, max_length=300)
    filters: str | None = Field(default=None, max_length=20_000)
    order_by: str | None = Field(default=None, max_length=1_000)
    columns: list[str] | None = Field(default=None, max_length=50)
    limit: int = Field(default=200, ge=1, le=2000)
    title: str | None = Field(default=None, max_length=200)


class BatchOut(BaseModel):
    """One batch/list job: progress now, download when done."""

    batch_id: UUID
    status: str
    entity: str
    mode: str
    total: int
    done: int
    error: str | None = None
    download_url: str | None = None
    result_size: int | None = None
    result_mime: str | None = None


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

_PAPER_SIZES = ("A3", "A4", "A5", "Letter", "Legal", "Custom")
_ORIENTATIONS = ("portrait", "landscape")


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


async def _validate_templates(*templates: str) -> None:
    """Compile-check templates in the killable child (save-time validation).

    Bombs pass compilation (nothing evaluates at compile time) and fail
    at render; syntax errors and blocked constructs fail here with a 400.
    """
    try:
        await validate_templates_async(*[source for source in templates if source])
    except PrintTemplateError as exc:
        raise errors.ValidationError(f"invalid template: {exc}") from exc


def _check_paper(
    paper_size: str | None,
    orientation: str | None,
    *,
    custom_width_mm: int | None = None,
    custom_height_mm: int | None = None,
) -> None:
    if paper_size is not None and paper_size not in _PAPER_SIZES:
        raise errors.ValidationError(
            f"invalid paper_size {paper_size!r}: expected one of {list(_PAPER_SIZES)}"
        )
    if orientation is not None and orientation not in _ORIENTATIONS:
        raise errors.ValidationError(
            f"invalid orientation {orientation!r}: expected one of {list(_ORIENTATIONS)}"
        )
    if paper_size == "Custom" and (custom_width_mm is None or custom_height_mm is None):
        raise errors.ValidationError(
            "Custom paper needs custom_width_mm and custom_height_mm (50-2000)"
        )


def _row_to_out(row: Any) -> PrintFormatOut:
    keys = set(row.keys()) if hasattr(row, "keys") else set()

    def _opt(name: str) -> Any:
        try:
            return row[name]
        except (KeyError, IndexError):
            return None

    return PrintFormatOut(
        id=row["id"],
        name=row["name"],
        entity=str(row["entity_key"]),
        title=row["title"],
        template=row["template"],
        header_html=row["header_html"] or "",
        footer_html=row["footer_html"] or "",
        header_first_page_html=_opt("header_first_page_html") or "",
        footer_first_page_html=_opt("footer_first_page_html") or "",
        paper_size=row["paper_size"],
        orientation=row["orientation"],
        margin_top_mm=row["margin_top_mm"],
        margin_bottom_mm=row["margin_bottom_mm"],
        margin_left_mm=row["margin_left_mm"],
        margin_right_mm=row["margin_right_mm"],
        custom_width_mm=_opt("custom_width_mm"),
        custom_height_mm=_opt("custom_height_mm"),
        show_page_numbers=bool(_opt("show_page_numbers")) if "show_page_numbers" in keys else True,
        show_watermark=bool(_opt("show_watermark")) if "show_watermark" in keys else True,
        is_default=bool(row["is_default"]),
        disabled=bool(row["disabled"]),
        is_system=bool(row["is_system"]),
        template_version=row["template_version"],
    )


async def _load_format_or_404(tx: TransactionContext, ctx: CurrentContext, format_id: UUID) -> Any:
    try:
        return await load_format_for_render(
            tx.connection, tenant_id=UUID(ctx.tenant_id), format_id=format_id
        )
    except LookupError as exc:
        raise errors.NotFound(f"unknown print format {format_id}") from exc


async def _clear_other_defaults(
    tx: TransactionContext, ctx: CurrentContext, *, entity_key: str, keep_id: UUID
) -> None:
    await tx.connection.execute(
        "UPDATE printing.print_format SET is_default = false, modified_at = now(),"
        " version = version + 1 WHERE tenant_id = $1 AND entity_key = $2"
        " AND id <> $3 AND is_default AND deleted_at IS NULL",
        UUID(ctx.tenant_id),
        entity_key,
        keep_id,
    )


async def _read_document_snapshot(
    engine: EngineHandle, entity_key: str, document_id: UUID
) -> dict[str, Any]:
    """Load the permission-filtered snapshot (404 when hidden or foreign)."""
    try:
        return await read_document(engine, entity_key, document_id)
    except errors.NotFound:
        raise
    except errors.DomainError as exc:
        raise errors.ValidationError(f"cannot print {entity_key}: {exc}") from exc


async def _require_document_print(
    engine: EngineHandle, entity_key: str, *, document_id: UUID | None = None
) -> None:
    """Require the ``print`` right on the document entity (403 without it).

    Read runs first (hidden rows read as 404 through the single read
    path); this gate only checks the caller holds ``print`` at all, so a
    hidden row still reads as 404 and a visible row without the grant
    reads as 403. Tenant Admin keeps the grant through module permissions.
    """
    bundle = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(
        bundle, engine=engine, entity_key=entity_key, right="print", document_id=document_id
    )


async def _write_format_version(connection: Any, *, tenant_id: UUID, format_row: Any) -> None:
    """Pin one immutable version row for the current format state."""
    version = int(format_row["template_version"] or 1)
    await connection.execute(
        "INSERT INTO printing.print_format_version"
        " (tenant_id, name, format_id, version_number, entity_key, title,"
        "  template, header_html, footer_html, header_first_page_html,"
        "  footer_first_page_html, paper_size, orientation,"
        "  show_page_numbers, show_watermark)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)"
        " ON CONFLICT DO NOTHING",
        tenant_id,
        f"PRINTFVER-{str(format_row['id'])[:8]}-v{version}",
        format_row["id"],
        version,
        str(format_row["entity_key"]),
        str(format_row["title"]),
        str(format_row["template"] or ""),
        str(format_row["header_html"] or ""),
        str(format_row["footer_html"] or ""),
        str(format_row.get("header_first_page_html") or ""),
        str(format_row.get("footer_first_page_html") or ""),
        str(format_row.get("paper_size") or "A4"),
        str(format_row.get("orientation") or "portrait"),
        bool(format_row.get("show_page_numbers", True)),
        bool(format_row.get("show_watermark", True)),
    )


async def _write_print_log(
    connection: Any,
    *,
    tenant_id: UUID,
    entity_key: str,
    document_id: UUID | None,
    format_id: UUID | None,
    format_version: int,
    output_kind: str,
    requested_by: UUID,
) -> None:
    """Append the audit row for one queued render (pdf/html/email)."""
    await connection.execute(
        "INSERT INTO printing.print_log"
        " (tenant_id, name, entity_key, document_id, format_id,"
        "  format_version, output_kind, requested_by)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
        tenant_id,
        f"PRINTLOG-{uuid.uuid4().hex[:12]}",
        entity_key,
        document_id,
        format_id,
        format_version,
        output_kind,
        requested_by,
    )


def _log_to_out(row: Any) -> PrintLogOut:
    return PrintLogOut(
        id=row["id"],
        entity=str(row["entity_key"]),
        document_id=row["document_id"],
        format_id=row["format_id"],
        format_version=int(row["format_version"] or 1),
        output_kind=str(row["output_kind"]),
        requested_by=row["requested_by"],
        created_at=row["created_at"] if "created_at" in set(row.keys()) else None,
    )


async def _collect_list_rows(
    engine: EngineHandle,
    entity_key: str,
    *,
    filters: str | None,
    order_by: str | None,
    columns: list[str] | None,
    limit: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Collect up to ``limit`` permission-filtered rows for a list print.

    Pages through :func:`list_documents` (keyset, max 200 per call) so a
    500-row print never widens the per-call cap. Raises 400 when more than
    ``limit`` rows match (narrow the filters) and when ``limit`` exceeds
    :data:`MAX_LIST_ROWS`.
    """
    if limit > MAX_LIST_ROWS:
        raise errors.ValidationError(
            f"list print limit is {limit} rows (at most {MAX_LIST_ROWS}): narrow the filters"
        )
    try:
        compiled, _etag = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
    except errors.NotFound as exc:
        raise errors.NotFound(f"unknown entity {entity_key!r}") from exc
    known = {field.name for field in compiled.fields} | {
        "id",
        "name",
        "version",
        "docstatus",
        "workflow_state",
        "owner_id",
        "created_at",
        "modified_at",
    }
    if columns:
        unknown = sorted(name for name in columns if name not in known)
        if unknown:
            raise errors.ValidationError(f"unknown column {unknown[0]!r} for {entity_key}")
        selected = list(columns)
    else:
        in_list = [field.name for field in compiled.fields if field.in_list_view]
        selected = (["name"] if "name" in known else []) + [
            name for name in in_list if name != "name"
        ]
        if not selected:
            selected = ["name"] if "name" in known else ["id"]
        selected = selected[:50]
    fields_param = ",".join(selected)
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while len(rows) < limit:
        page_limit = min(200, limit - len(rows))
        page = await list_documents(
            engine,
            entity_key,
            filters=filters,
            fields=fields_param,
            order_by=order_by,
            limit=page_limit,
            cursor=cursor,
        )
        items = list(page.get("items") or page.get("data") or [])
        if not items:
            break
        rows.extend(items)
        cursor = page.get("next_cursor") or page.get("cursor")
        if not cursor or len(items) < page_limit:
            break
    if len(rows) >= limit:
        # Probe one more row: a full page may hide more matches.
        probe = await list_documents(
            engine,
            entity_key,
            filters=filters,
            fields="id",
            order_by=order_by,
            limit=1,
            cursor=cursor,
        )
        probe_items = list(probe.get("items") or probe.get("data") or [])
        if probe_items:
            raise errors.ValidationError(
                f"list exceeds {limit} rows (at most {MAX_LIST_ROWS}): narrow the filters"
            )
    return rows[:limit], selected


def _batch_to_out(row: Any, *, download_url: str | None = None) -> BatchOut:
    return BatchOut(
        batch_id=row["id"],
        status=str(row["status"]),
        entity=str(row["entity_key"]),
        mode=str(row["mode"]),
        total=int(row["total"] or 0),
        done=int(row["done_count"] or 0),
        error=row["error"],
        download_url=download_url,
        result_size=row["result_size"],
        result_mime=row["result_mime"],
    )


async def _batch_response(tx: TransactionContext, row: Any) -> BatchOut:
    download_url: str | None = None
    if row["status"] == "done" and row["result_key"]:
        try:
            download_url = download_url_for_batch(s3_settings_from_env(), row["result_key"])
        except Exception:
            download_url = None
    return _batch_to_out(row, download_url=download_url)


async def _sample_document(
    tx: TransactionContext, tenant_id: UUID, entity_key: str
) -> dict[str, Any]:
    """Sample data for previews without a document (never stored)."""
    try:
        compiled, _etag = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)
    except errors.NotFound as exc:
        raise errors.NotFound(f"unknown entity {entity_key!r}") from exc
    sample: dict[str, Any] = {"name": "SAMPLE-00001", "version": 1}
    for field in compiled.fields:
        sample[field.name] = _sample_value(field.type, field.name, field.options)
    return sample


def _sample_value(field_type: str, name: str, options: dict[str, Any] | None) -> Any:
    if field_type == "check":
        return True
    if field_type == "int":
        return 3
    if field_type in ("decimal", "currency", "percent", "quantity"):
        return 1234.5
    if field_type == "date":
        return date.today().isoformat()
    if field_type == "datetime":
        return datetime.now().replace(microsecond=0).isoformat()
    if field_type == "time":
        return "14:30"
    if field_type in ("select", "multi_select"):
        choices = (options or {}).get("choices") if options else None
        if isinstance(choices, list) and choices:
            return choices[0]
        return "Sample"
    if field_type in ("table", "json"):
        return []
    return f"Sample {name.replace('_', ' ')}"


async def _template_context(
    engine: EngineHandle,
    format_row: Mapping[str, Any],
    entity_key: str,
    document: Mapping[str, Any],
) -> dict[str, Any]:
    row = await engine.tx.connection.fetchrow(
        "SELECT t.name, t.default_language,"
        " (SELECT c.language FROM core.company c"
        "   WHERE c.tenant_id = t.id AND c.deleted_at IS NULL"
        "   ORDER BY c.created_at, c.id LIMIT 1) AS company_language"
        " FROM core.tenant t WHERE t.id = $1",
        engine.tenant_id,
    )
    document_language = document.get("language")
    language = (
        str(document_language)
        if isinstance(document_language, str) and document_language.strip()
        else str(
            (row["company_language"] if row else None)
            or (row["default_language"] if row else None)
            or "en"
        )
    )
    return build_template_context(
        document,
        format_title=str(format_row.get("title") or ""),
        entity_key=entity_key,
        template_version=int(format_row.get("template_version") or 1),
        tenant_id=engine.tenant_id,
        tenant_name=str(row["name"] or "") if row else "",
        document_version=int(document.get("version") or 1),
        theme=await load_theme_for_print(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            company_id=snapshot_company_id(document),
        ),
        language=language,
    )


async def _render_preview_html(
    engine: EngineHandle,
    format_row: Mapping[str, Any],
    entity_key: str,
    document: Mapping[str, Any],
) -> str:
    context = await _template_context(engine, format_row, entity_key, document)
    try:
        body = await render_html_async(str(format_row.get("template") or ""), context)
        header_source = str(format_row.get("header_html") or "")
        footer_source = str(format_row.get("footer_html") or "")
        header_first_source = str(format_row.get("header_first_page_html") or "")
        footer_first_source = str(format_row.get("footer_first_page_html") or "")
        header = await render_html_async(header_source, context) if header_source else ""
        footer = await render_html_async(footer_source, context) if footer_source else ""
        header_first = (
            await render_html_async(header_first_source, context) if header_first_source else ""
        )
        footer_first = (
            await render_html_async(footer_first_source, context) if footer_first_source else ""
        )
    except PrintTemplateError as exc:
        raise errors.ValidationError(f"template error: {exc}") from exc
    page = page_options_from_format(format_row)
    watermark = watermark_for_snapshot(document, show=bool(format_row.get("show_watermark", True)))
    return wrap_document_html(
        body,
        header_html=header,
        footer_html=footer,
        header_first_html=header_first,
        footer_first_html=footer_first,
        watermark=watermark,
        options=page,
        title=str(format_row.get("title") or ""),
    )


def _job_to_out(row: Any, *, download_url: str | None = None) -> JobOut:
    return JobOut(
        job_id=row["id"],
        status=row["status"],
        entity=str(row["entity_key"]),
        document_id=row["document_id"],
        format_id=row["format_id"],
        format_version=row["format_version"],
        document_version=row["document_version"],
        error=row["error"],
        download_url=download_url,
        pdf_size=row["pdf_size"],
    )


# --------------------------------------------------------------------------
# Format CRUD
# --------------------------------------------------------------------------


@router.get(
    "/formats",
    response_model=list[PrintFormatOut],
    summary="List print formats",
    operation_id="printing_list_formats",
)
async def list_formats(
    ctx: ReadFormat,
    tx: TransactionContext,
    entity: str | None = Query(default=None, max_length=300),
    include_disabled: bool = Query(default=False),
) -> list[PrintFormatOut]:
    """List the tenant's print formats, newest first (members may read)."""
    _ = ctx
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    params: list[Any] = [UUID(ctx.tenant_id)]
    if entity:
        clauses.append("entity_key = $2")
        params.append(entity)
    if not include_disabled:
        clauses.append("disabled = false")
    rows = await tx.connection.fetch(
        "SELECT id, name, entity_key, title, template, header_html, footer_html,"
        " header_first_page_html, footer_first_page_html,"
        " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
        " margin_left_mm, margin_right_mm, custom_width_mm, custom_height_mm,"
        " show_page_numbers, show_watermark,"
        " is_default, disabled, is_system,"
        " template_version FROM printing.print_format"
        f" WHERE {' AND '.join(clauses)} ORDER BY modified_at DESC",
        *params,
    )
    return [_row_to_out(row) for row in rows]


@router.post(
    "/formats",
    response_model=PrintFormatOut,
    status_code=201,
    summary="Create a print format",
    operation_id="printing_create_format",
)
async def create_format(
    ctx: WriteFormat, tx: TransactionContext, body: PrintFormatCreate
) -> PrintFormatOut:
    """Create a tenant format (Tenant Admin; validates geometry and compiles)."""
    _ = ctx
    _check_paper(
        body.paper_size,
        body.orientation,
        custom_width_mm=body.custom_width_mm,
        custom_height_mm=body.custom_height_mm,
    )
    await _validate_templates(
        body.template,
        body.header_html,
        body.footer_html,
        body.header_first_page_html,
        body.footer_first_page_html,
    )
    try:
        compiled, _etag = await get_compiled_entity(
            tx, tenant_id=UUID(ctx.tenant_id), entity_key=body.entity
        )
    except errors.NotFound as exc:
        raise errors.ValidationError(f"unknown entity {body.entity!r}") from exc
    _ = compiled
    try:
        row = await tx.connection.fetchrow(
            "INSERT INTO printing.print_format (tenant_id, name, entity_key, title,"
            " template, header_html, footer_html, header_first_page_html,"
            " footer_first_page_html, paper_size, orientation,"
            " margin_top_mm, margin_bottom_mm, margin_left_mm, margin_right_mm,"
            " custom_width_mm, custom_height_mm, show_page_numbers, show_watermark,"
            " is_default, disabled, is_system, template_version)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13,"
            " $14, $15, $16, $17, $18, $19, $20, $21, false, 1)"
            " RETURNING id, name, entity_key, title, template, header_html, footer_html,"
            " header_first_page_html, footer_first_page_html,"
            " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
            " margin_left_mm, margin_right_mm, custom_width_mm, custom_height_mm,"
            " show_page_numbers, show_watermark,"
            " is_default, disabled, is_system, template_version",
            UUID(ctx.tenant_id),
            f"PRINTF-{body.title}",
            body.entity,
            body.title,
            body.template,
            body.header_html,
            body.footer_html,
            body.header_first_page_html,
            body.footer_first_page_html,
            body.paper_size,
            body.orientation,
            body.margin_top_mm,
            body.margin_bottom_mm,
            body.margin_left_mm,
            body.margin_right_mm,
            body.custom_width_mm,
            body.custom_height_mm,
            body.show_page_numbers,
            body.show_watermark,
            body.is_default,
            body.disabled,
        )
    except asyncpg.UniqueViolationError as exc:
        raise errors.ConflictError(
            f"a print format titled {body.title!r} already exists for {body.entity}"
        ) from exc
    assert row is not None
    await _write_format_version(tx.connection, tenant_id=UUID(ctx.tenant_id), format_row=row)
    if body.is_default:
        await _clear_other_defaults(tx, ctx, entity_key=body.entity, keep_id=row["id"])
        row = await _load_format_or_404(tx, ctx, row["id"])
    return _row_to_out(row)


@router.get(
    "/formats/fields",
    response_model=list[FieldInfo],
    summary="Template variables for an entity",
    operation_id="printing_format_fields",
)
async def format_fields(
    ctx: ReadFormat,
    tx: TransactionContext,
    entity: str = Query(min_length=1, max_length=300),
) -> list[FieldInfo]:
    """List ``{{ doc.* }}`` variables for the editor's field picker."""
    _ = ctx
    try:
        compiled, _etag = await get_compiled_entity(
            tx, tenant_id=UUID(ctx.tenant_id), entity_key=entity
        )
    except errors.NotFound as exc:
        raise errors.NotFound(f"unknown entity {entity!r}") from exc
    standard = [
        FieldInfo(name="name", label="Name", type="data"),
        FieldInfo(name="version", label="Version", type="int"),
    ]
    return standard + [
        FieldInfo(name=field.name, label=field.label, type=field.type) for field in compiled.fields
    ]


@router.get(
    "/formats/{format_id}",
    response_model=PrintFormatOut,
    summary="Get a print format",
    operation_id="printing_get_format",
)
async def get_format(ctx: ReadFormat, tx: TransactionContext, format_id: UUID) -> PrintFormatOut:
    """Get one format (404 for another tenant's row: RLS scopes the read)."""
    _ = ctx
    return _row_to_out(await _load_format_or_404(tx, ctx, format_id))


@router.patch(
    "/formats/{format_id}",
    response_model=PrintFormatOut,
    summary="Update a print format",
    operation_id="printing_update_format",
)
async def update_format(
    ctx: WriteFormat, tx: TransactionContext, format_id: UUID, body: PrintFormatUpdate
) -> PrintFormatOut:
    """Patch a format; template edits bump ``template_version`` (render pins it)."""
    _ = ctx
    row = await _load_format_or_404(tx, ctx, format_id)
    updates: dict[str, Any] = {}
    for field in (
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
    ):
        value = getattr(body, field)
        if value is not None:
            updates[field] = value
    if not updates:
        return _row_to_out(row)
    template_changed = any(
        key in updates
        for key in (
            "template",
            "header_html",
            "footer_html",
            "header_first_page_html",
            "footer_first_page_html",
        )
    )
    if template_changed:
        await _validate_templates(
            *(
                updates[key]
                for key in (
                    "template",
                    "header_html",
                    "footer_html",
                    "header_first_page_html",
                    "footer_first_page_html",
                )
                if key in updates
            )
        )
    _check_paper(
        updates.get("paper_size") if "paper_size" in updates else None,
        updates.get("orientation") if "orientation" in updates else None,
        custom_width_mm=updates.get("custom_width_mm")
        if "custom_width_mm" in updates
        else (row.get("custom_width_mm") if updates.get("paper_size") == "Custom" else None),
        custom_height_mm=updates.get("custom_height_mm")
        if "custom_height_mm" in updates
        else (row.get("custom_height_mm") if updates.get("paper_size") == "Custom" else None),
    )
    set_clauses = [f"{column} = ${index + 1}" for index, column in enumerate(updates)]
    params: list[Any] = list(updates.values())
    if template_changed:
        set_clauses.append("template_version = template_version + 1")
    set_clauses.extend(("modified_at = now()", "version = version + 1"))
    try:
        updated = await tx.connection.fetchrow(
            "UPDATE printing.print_format"
            f" SET {', '.join(set_clauses)}"
            f" WHERE id = ${len(params) + 1} AND tenant_id = ${len(params) + 2}"
            " AND deleted_at IS NULL"
            " RETURNING id, name, entity_key, title, template, header_html, footer_html,"
            " header_first_page_html, footer_first_page_html,"
            " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
            " margin_left_mm, margin_right_mm, custom_width_mm, custom_height_mm,"
            " show_page_numbers, show_watermark,"
            " is_default, disabled, is_system, template_version",
            *params,
            format_id,
            UUID(ctx.tenant_id),
        )
    except asyncpg.UniqueViolationError as exc:
        raise errors.ConflictError("that title is already used for this entity") from exc
    assert updated is not None
    if template_changed:
        await _write_format_version(
            tx.connection, tenant_id=UUID(ctx.tenant_id), format_row=updated
        )
    if updates.get("is_default"):
        await _clear_other_defaults(
            tx, ctx, entity_key=str(updated["entity_key"]), keep_id=updated["id"]
        )
    return _row_to_out(updated)


@router.delete(
    "/formats/{format_id}",
    status_code=204,
    summary="Delete a print format",
    operation_id="printing_delete_format",
)
async def delete_format(ctx: DeleteFormat, tx: TransactionContext, format_id: UUID) -> Response:
    """Delete a tenant format (module formats: disable or copy, never delete)."""
    _ = ctx
    row = await _load_format_or_404(tx, ctx, format_id)
    if row["is_system"]:
        raise errors.ConflictError(
            "module print formats cannot be deleted: disable them or save an edited copy"
        )
    await tx.connection.execute(
        "UPDATE printing.print_format SET deleted_at = now(), modified_at = now()"
        " WHERE id = $1 AND tenant_id = $2",
        format_id,
        UUID(ctx.tenant_id),
    )
    return Response(status_code=204)


# --------------------------------------------------------------------------
# Preview and render
# --------------------------------------------------------------------------


@router.post(
    "/formats/{format_id}/preview",
    response_model=PreviewResponse,
    summary="Preview a print format",
    operation_id="printing_preview_format",
)
async def preview_format(
    ctx: ReadFormat,
    tx: TransactionContext,
    registries: RegistriesContext,
    format_id: UUID,
    body: PreviewRequest,
) -> PreviewResponse:
    """Render HTML for the editor preview (sanitised, with a strict CSP).

    Pass ``document_id`` for real data (the document's ``read`` grant
    applies; hidden rows read as 404) or ``sample: true`` for generated
    placeholder data. Disabled formats still preview: the editor edits
    them before re-enabling.
    """
    _ = ctx
    engine = _engine(ctx, tx, registries)
    format_row = await _load_format_or_404(tx, ctx, format_id)
    if body.entity != str(format_row["entity_key"]):
        raise errors.ValidationError(f"format is for {format_row['entity_key']}, not {body.entity}")
    if body.document_id is not None:
        document = await _read_document_snapshot(engine, body.entity, body.document_id)
    elif body.sample:
        document = await _sample_document(tx, UUID(ctx.tenant_id), body.entity)
    else:
        raise errors.ValidationError("preview needs document_id or sample: true")
    html = await _render_preview_html(engine, format_row, body.entity, document)
    return PreviewResponse(html=sanitize_preview_html(html))


@router.post(
    "/formats/{format_id}/render",
    response_model=JobOut,
    status_code=202,
    summary="Render a document to PDF",
    operation_id="printing_render_document",
)
async def render_document(
    ctx: ReadFormat,
    tx: TransactionContext,
    registries: RegistriesContext,
    format_id: UUID,
    body: RenderRequest,
) -> JobOut:
    """Enqueue a PDF render (idempotent per document, format and versions).

    Requires ``read`` and ``print`` on the document's entity: ownership
    and record rules apply, and another tenant's document reads as 404.
    The permission-filtered snapshot is pinned on the job row, so the
    worker renders exactly what the caller saw. A live job for the same
    (document, format, document version, template version) is returned
    instead of rendering twice. Queuing writes the print log (``pdf``).
    """
    engine = _engine(ctx, tx, registries)
    format_row = await _load_format_or_404(tx, ctx, format_id)
    if format_row["disabled"]:
        raise errors.ConflictError("this print format is disabled")
    if body.entity != str(format_row["entity_key"]):
        raise errors.ValidationError(f"format is for {format_row['entity_key']}, not {body.entity}")
    document = await _read_document_snapshot(engine, body.entity, body.document_id)
    await _require_document_print(engine, body.entity, document_id=body.document_id)
    if not snapshot_size_ok(document):
        raise errors.ValidationError(
            f"document snapshot exceeds {MAX_SNAPSHOT_BYTES} bytes and cannot be pinned"
        )
    await _require_render_available(tx)
    tenant_id = UUID(ctx.tenant_id)
    document_version = int(document.get("version") or 1)
    format_version = int(format_row["template_version"] or 1)
    existing = await tx.connection.fetchrow(
        "SELECT id, status, entity_key, document_id, format_id, format_version,"
        " document_version, error, pdf_key, pdf_size FROM printing.print_job"
        " WHERE tenant_id = $1 AND entity_key = $2 AND document_id = $3"
        " AND format_id = $4 AND document_version = $5 AND format_version = $6"
        " AND status IN ('queued', 'rendering', 'done') AND deleted_at IS NULL",
        tenant_id,
        body.entity,
        body.document_id,
        format_id,
        document_version,
        format_version,
    )
    if existing is not None:
        return await _job_response(tx, existing)
    try:
        row = await tx.connection.fetchrow(
            "INSERT INTO printing.print_job (tenant_id, name, format_id, entity_key,"
            " document_id, document_version, format_version, document_snapshot,"
            " status, requested_by)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, 'queued', $9)"
            " RETURNING id, status, entity_key, document_id, format_id,"
            " format_version, document_version, error, pdf_key, pdf_size",
            tenant_id,
            f"PRINTJOB-{body.document_id.hex[:8]}-{uuid.uuid4().hex[:8]}",
            format_id,
            body.entity,
            body.document_id,
            document_version,
            format_version,
            json.dumps(document, default=str),
            UUID(ctx.user_id),
        )
    except asyncpg.UniqueViolationError:
        existing = await tx.connection.fetchrow(
            "SELECT id, status, entity_key, document_id, format_id, format_version,"
            " document_version, error, pdf_key, pdf_size FROM printing.print_job"
            " WHERE tenant_id = $1 AND entity_key = $2 AND document_id = $3"
            " AND format_id = $4 AND document_version = $5 AND format_version = $6"
            " AND status IN ('queued', 'rendering', 'done') AND deleted_at IS NULL",
            tenant_id,
            body.entity,
            body.document_id,
            format_id,
            document_version,
            format_version,
        )
        assert existing is not None
        return await _job_response(tx, existing)
    assert row is not None
    await emit_render_requested(tx.connection, tenant_id=tenant_id, job_id=row["id"])
    await _write_print_log(
        tx.connection,
        tenant_id=tenant_id,
        entity_key=body.entity,
        document_id=body.document_id,
        format_id=format_id,
        format_version=format_version,
        output_kind="pdf",
        requested_by=UUID(ctx.user_id),
    )
    return await _job_response(tx, row)


async def _job_response(tx: TransactionContext, row: Any) -> JobOut:
    download_url: str | None = None
    if row["status"] == "done" and row["pdf_key"]:
        try:
            download_url = download_url_for_job(s3_settings_from_env(), row["pdf_key"])
        except Exception:
            download_url = None
    return _job_to_out(row, download_url=download_url)


@router.get(
    "/jobs/{job_id}",
    response_model=JobOut,
    summary="Print job status",
    operation_id="printing_get_job",
)
async def get_job(ctx: ReadJob, tx: TransactionContext, job_id: UUID) -> JobOut:
    """Job status with a presigned download when done (own jobs, admins all)."""
    row = await tx.connection.fetchrow(
        "SELECT id, status, entity_key, document_id, format_id, format_version,"
        " document_version, error, pdf_key, pdf_size, requested_by"
        " FROM printing.print_job WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        job_id,
        UUID(ctx.tenant_id),
    )
    if row is None:
        raise errors.NotFound(f"unknown print job {job_id}")
    if "Tenant Admin" not in ctx.roles and row["requested_by"] != UUID(ctx.user_id):
        raise errors.NotFound(f"unknown print job {job_id}")
    return await _job_response(tx, row)


# --------------------------------------------------------------------------
# Versions, HTML, log, lists and batches (slice 1)
# --------------------------------------------------------------------------


@router.get(
    "/formats/{format_id}/versions",
    response_model=list[FormatVersionOut],
    summary="List format versions",
    operation_id="printing_list_versions",
)
async def list_versions(
    ctx: ReadFormat, tx: TransactionContext, format_id: UUID
) -> list[FormatVersionOut]:
    """Immutable history of a format (newest first; restores as new)."""
    _ = ctx
    await _load_format_or_404(tx, ctx, format_id)
    rows = await tx.connection.fetch(
        "SELECT version_number, title, template, header_html, footer_html,"
        " paper_size, orientation, created_at FROM printing.print_format_version"
        " WHERE tenant_id = $1 AND format_id = $2 AND deleted_at IS NULL"
        " ORDER BY version_number DESC",
        UUID(ctx.tenant_id),
        format_id,
    )
    return [
        FormatVersionOut(
            version=int(row["version_number"]),
            title=str(row["title"]),
            template=str(row["template"]),
            header_html=str(row["header_html"] or ""),
            footer_html=str(row["footer_html"] or ""),
            paper_size=str(row["paper_size"]),
            orientation=str(row["orientation"]),
            created_at=row["created_at"],
        )
        for row in rows
    ]


@router.post(
    "/formats/{format_id}/restore",
    response_model=PrintFormatOut,
    summary="Restore a version as new",
    operation_id="printing_restore_version",
)
async def restore_version(
    ctx: WriteFormat, tx: TransactionContext, format_id: UUID, body: RestoreRequest
) -> PrintFormatOut:
    """Copy an old version into the format as a new version (history kept)."""
    _ = ctx
    row = await _load_format_or_404(tx, ctx, format_id)
    version = await tx.connection.fetchrow(
        "SELECT title, template, header_html, footer_html, paper_size, orientation"
        " FROM printing.print_format_version"
        " WHERE tenant_id = $1 AND format_id = $2 AND version_number = $3"
        " AND deleted_at IS NULL",
        UUID(ctx.tenant_id),
        format_id,
        body.version,
    )
    if version is None:
        raise errors.NotFound(f"unknown version {body.version} for format {format_id}")
    await _validate_templates(str(version["template"]))
    updated = await tx.connection.fetchrow(
        "UPDATE printing.print_format SET title = $1, template = $2,"
        " header_html = $3, footer_html = $4, paper_size = $5, orientation = $6,"
        " template_version = template_version + 1,"
        " modified_at = now(), version = version + 1"
        " WHERE id = $7 AND tenant_id = $8 AND deleted_at IS NULL"
        " RETURNING id, name, entity_key, title, template, header_html, footer_html,"
        " header_first_page_html, footer_first_page_html,"
        " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
        " margin_left_mm, margin_right_mm, custom_width_mm, custom_height_mm,"
        " show_page_numbers, show_watermark,"
        " is_default, disabled, is_system, template_version",
        str(version["title"]),
        str(version["template"]),
        str(version["header_html"] or ""),
        str(version["footer_html"] or ""),
        str(version["paper_size"]),
        str(version["orientation"]),
        format_id,
        UUID(ctx.tenant_id),
    )
    assert updated is not None
    await _write_format_version(tx.connection, tenant_id=UUID(ctx.tenant_id), format_row=updated)
    _ = row
    return _row_to_out(updated)


@router.post(
    "/formats/{format_id}/html",
    response_model=HtmlResponse,
    summary="Printable HTML for browser printing",
    operation_id="printing_format_html",
)
async def format_html(
    ctx: ReadFormat,
    tx: TransactionContext,
    registries: RegistriesContext,
    format_id: UUID,
    body: RenderRequest,
) -> HtmlResponse:
    """Full HTML for browser print (logged as ``html``; sanitised preview CSP).

    Requires ``read`` and ``print`` on the document: the same snapshot the
    worker would pin renders here, so the browser sees exactly what the
    PDF would contain.
    """
    _ = ctx
    engine = _engine(ctx, tx, registries)
    format_row = await _load_format_or_404(tx, ctx, format_id)
    if format_row["disabled"]:
        raise errors.ConflictError("this print format is disabled")
    if body.entity != str(format_row["entity_key"]):
        raise errors.ValidationError(f"format is for {format_row['entity_key']}, not {body.entity}")
    document = await _read_document_snapshot(engine, body.entity, body.document_id)
    await _require_document_print(engine, body.entity, document_id=body.document_id)
    html = await _render_preview_html(engine, format_row, body.entity, document)
    await _write_print_log(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        entity_key=body.entity,
        document_id=body.document_id,
        format_id=format_id,
        format_version=int(format_row["template_version"] or 1),
        output_kind="html",
        requested_by=UUID(ctx.user_id),
    )
    return HtmlResponse(html=sanitize_preview_html(html))


@router.get(
    "/logs",
    response_model=list[PrintLogOut],
    summary="Print log (Tenant Admin)",
    operation_id="printing_list_logs",
)
async def list_logs(
    ctx: WriteFormat,
    tx: TransactionContext,
    entity: str | None = Query(default=None, max_length=300),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[PrintLogOut]:
    """Who printed or previewed what, with which format+version (admins)."""
    _ = ctx
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    params: list[Any] = [UUID(ctx.tenant_id)]
    if entity:
        clauses.append("entity_key = $2")
        params.append(entity)
    rows = await tx.connection.fetch(
        "SELECT id, entity_key, document_id, format_id, format_version,"
        " output_kind, requested_by, created_at FROM printing.print_log"
        f" WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT {int(limit)}",
        *params,
    )
    return [_log_to_out(row) for row in rows]


@router.post(
    "/lists/render",
    response_model=BatchOut,
    status_code=202,
    summary="Print a list view as a table",
    operation_id="printing_render_list",
)
async def render_list(
    ctx: ReadFormat,
    tx: TransactionContext,
    registries: RegistriesContext,
    body: ListRenderRequest,
) -> BatchOut:
    """Queue a list print (built-in table format; same worker job path).

    The current list view — filters, sort and visible columns — renders as
    a table with repeating headers. Bounded by ``MAX_LIST_ROWS`` (500):
    beyond it the API returns a clear 400. Requires ``read`` and ``print``
    on the entity; rows and columns are the permission-filtered list the
    caller saw.
    """
    engine = _engine(ctx, tx, registries)
    await _require_document_print(engine, body.entity)
    if body.mode if hasattr(body, "mode") else False:  # pragma: no cover - guard
        raise errors.ValidationError("unknown list mode")
    if body.columns is not None and len(body.columns) > 50:
        raise errors.ValidationError("at most 50 columns per list print")
    await _require_render_available(tx)
    rows, columns = await _collect_list_rows(
        engine,
        body.entity,
        filters=body.filters,
        order_by=body.order_by,
        columns=body.columns,
        limit=body.limit,
    )
    tenant_id = UUID(ctx.tenant_id)
    batch = await tx.connection.fetchrow(
        "INSERT INTO printing.print_batch (tenant_id, name, entity_key, format_id,"
        " format_version, mode, status, total, done_count, document_ids,"
        " list_params, document_snapshots, list_columns, requested_by)"
        " VALUES ($1, $2, $3, NULL, 1, 'list', 'queued', $4, 0, '{}',"
        " $5::jsonb, $6::jsonb, $7::jsonb, $8)"
        " RETURNING id, status, entity_key, mode, total, done_count,"
        " error, result_key, result_size, result_mime",
        tenant_id,
        f"PRINTBATCH-{uuid.uuid4().hex[:8]}",
        body.entity,
        len(rows),
        json.dumps(
            {
                "filters": body.filters,
                "order_by": body.order_by,
                "title": body.title or body.entity,
            }
        ),
        json.dumps(rows, default=str),
        json.dumps(columns),
        UUID(ctx.user_id),
    )
    assert batch is not None
    await emit_batch_requested(tx.connection, tenant_id=tenant_id, batch_id=batch["id"])
    await _write_print_log(
        tx.connection,
        tenant_id=tenant_id,
        entity_key=body.entity,
        document_id=None,
        format_id=None,
        format_version=1,
        output_kind="pdf",
        requested_by=UUID(ctx.user_id),
    )
    return await _batch_response(tx, batch)


@router.post(
    "/batches/render",
    response_model=BatchOut,
    status_code=202,
    summary="Batch print many documents",
    operation_id="printing_render_batch",
)
async def render_batch(
    ctx: ReadFormat,
    tx: TransactionContext,
    registries: RegistriesContext,
    body: BatchRenderRequest,
) -> BatchOut:
    """Queue a batch (many documents to one PDF, or one PDF each as ZIP).

    Returns 202 with the batch id immediately; the worker renders in
    chunks with progress (``done``/``total``) and the caller polls
    ``GET /batches/{id}`` (toast-style status; an optional
    ``notifications.send`` follows with ``fallback="skip"``). Requires
    ``read`` and ``print`` on the entity; every snapshot is pinned at
    request time, so fields above the caller's level never render —
    including in batches. Bounded by ``MAX_BATCH_DOCUMENTS`` (500).
    """
    if body.mode not in ("combined", "zip"):
        raise errors.ValidationError(f"invalid mode {body.mode!r}: expected 'combined' or 'zip'")
    if len(body.document_ids) > MAX_BATCH_DOCUMENTS:
        raise errors.ValidationError(
            f"batch has {len(body.document_ids)} documents"
            f" (at most {MAX_BATCH_DOCUMENTS}): split the selection"
        )
    # The format is resolved from the entity default: callers pick
    # documents, not templates. Disabled formats never render.
    default_format = await tx.connection.fetchrow(
        "SELECT id, template_version FROM printing.print_format"
        " WHERE tenant_id = $1 AND entity_key = $2 AND is_default"
        " AND NOT disabled AND deleted_at IS NULL ORDER BY modified_at DESC LIMIT 1",
        UUID(ctx.tenant_id),
        body.entity,
    )
    if default_format is None:
        default_format = await tx.connection.fetchrow(
            "SELECT id, template_version FROM printing.print_format"
            " WHERE tenant_id = $1 AND entity_key = $2 AND NOT disabled"
            " AND deleted_at IS NULL ORDER BY modified_at DESC LIMIT 1",
            UUID(ctx.tenant_id),
            body.entity,
        )
    if default_format is None:
        raise errors.ConflictError(f"no enabled print format for {body.entity}")
    engine = _engine(ctx, tx, registries)
    await _require_document_print(engine, body.entity)
    await _require_render_available(tx)
    snapshots: list[dict[str, Any]] = []
    for document_id in body.document_ids:
        snapshot = await _read_document_snapshot(engine, body.entity, document_id)
        if not snapshot_size_ok(snapshot):
            raise errors.ValidationError(
                f"document {document_id} exceeds {MAX_SNAPSHOT_BYTES} bytes and cannot print"
            )
        snapshots.append(snapshot)
    tenant_id = UUID(ctx.tenant_id)
    format_id: UUID = default_format["id"]
    format_version = int(default_format["template_version"] or 1)
    batch = await tx.connection.fetchrow(
        "INSERT INTO printing.print_batch (tenant_id, name, entity_key, format_id,"
        " format_version, mode, status, total, done_count, document_ids,"
        " list_params, document_snapshots, list_columns, requested_by)"
        " VALUES ($1, $2, $3, $4, $5, $6, 'queued', $7, 0, $8::uuid[],"
        " '{}'::jsonb, $9::jsonb, '[]'::jsonb, $10)"
        " RETURNING id, status, entity_key, mode, total, done_count,"
        " error, result_key, result_size, result_mime",
        tenant_id,
        f"PRINTBATCH-{uuid.uuid4().hex[:8]}",
        body.entity,
        format_id,
        format_version,
        body.mode,
        len(snapshots),
        list(body.document_ids),
        json.dumps(snapshots, default=str),
        UUID(ctx.user_id),
    )
    assert batch is not None
    await emit_batch_requested(tx.connection, tenant_id=tenant_id, batch_id=batch["id"])
    for snapshot in snapshots:
        snapshot_id = snapshot.get("id")
        try:
            parsed_id = UUID(str(snapshot_id)) if snapshot_id else None
        except ValueError:
            parsed_id = None
        await _write_print_log(
            tx.connection,
            tenant_id=tenant_id,
            entity_key=body.entity,
            document_id=parsed_id,
            format_id=format_id,
            format_version=format_version,
            output_kind="pdf",
            requested_by=UUID(ctx.user_id),
        )
    return await _batch_response(tx, batch)


@router.get(
    "/batches/{batch_id}",
    response_model=BatchOut,
    summary="Batch job status",
    operation_id="printing_get_batch",
)
async def get_batch(ctx: ReadJob, tx: TransactionContext, batch_id: UUID) -> BatchOut:
    """Batch progress with a presigned download when done (own jobs, admins all)."""
    row = await tx.connection.fetchrow(
        "SELECT id, status, entity_key, mode, total, done_count, error,"
        " result_key, result_size, result_mime, requested_by"
        " FROM printing.print_batch WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        batch_id,
        UUID(ctx.tenant_id),
    )
    if row is None:
        raise errors.NotFound(f"unknown print batch {batch_id}")
    if "Tenant Admin" not in ctx.roles and row["requested_by"] != UUID(ctx.user_id):
        raise errors.NotFound(f"unknown print batch {batch_id}")
    return await _batch_response(tx, row)
