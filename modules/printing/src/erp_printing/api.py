"""Printing module API routers: ``/api/v1/m/printing/...`` (issue #51).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/printing`` with the router-level auth, tenant, rate-limit and
enablement guard, so the routes below only declare their own grants
(``ARCHITECTURE.md`` §9.4, §10.6).

Format management is Tenant Admin work (``write`` on
``printing.PrintFormat``); members read. Rendering a document needs the
document's own ``read`` grant — record rules and field permissions apply
through the single read path (:func:`read_document`), so a hidden or
foreign-tenant document reads as 404, and the pinned snapshot contains
exactly what the caller was allowed to see. Module formats
(``is_system``) follow the customization layering rule: disable or copy,
never delete.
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
from erp_api.resource.compiled import EngineHandle
from erp_api.resource.read import read_document
from erp_core import errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import require_permission
from erp_core.storage import s3_settings_from_env
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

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
    page_options_from_format,
    snapshot_size_ok,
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
    paper_size: str
    orientation: str
    margin_top_mm: int
    margin_bottom_mm: int
    margin_left_mm: int
    margin_right_mm: int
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
    paper_size: str = Field(default="A4")
    orientation: str = Field(default="portrait")
    margin_top_mm: int = Field(default=15, ge=0, le=100)
    margin_bottom_mm: int = Field(default=15, ge=0, le=100)
    margin_left_mm: int = Field(default=15, ge=0, le=100)
    margin_right_mm: int = Field(default=15, ge=0, le=100)
    is_default: bool = False
    disabled: bool = False


class PrintFormatUpdate(BaseModel):
    """Patch a format; template edits bump ``template_version``."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    template: str | None = Field(default=None, min_length=1, max_length=MAX_TEMPLATE_SIZE)
    header_html: str | None = Field(default=None, max_length=100_000)
    footer_html: str | None = Field(default=None, max_length=100_000)
    paper_size: str | None = None
    orientation: str | None = None
    margin_top_mm: int | None = Field(default=None, ge=0, le=100)
    margin_bottom_mm: int | None = Field(default=None, ge=0, le=100)
    margin_left_mm: int | None = Field(default=None, ge=0, le=100)
    margin_right_mm: int | None = Field(default=None, ge=0, le=100)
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


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

_PAPER_SIZES = ("A4", "A5", "Letter", "Legal")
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


def _check_paper(paper_size: str | None, orientation: str | None) -> None:
    if paper_size is not None and paper_size not in _PAPER_SIZES:
        raise errors.ValidationError(
            f"invalid paper_size {paper_size!r}: expected one of {list(_PAPER_SIZES)}"
        )
    if orientation is not None and orientation not in _ORIENTATIONS:
        raise errors.ValidationError(
            f"invalid orientation {orientation!r}: expected one of {list(_ORIENTATIONS)}"
        )


def _row_to_out(row: Any) -> PrintFormatOut:
    return PrintFormatOut(
        id=row["id"],
        name=row["name"],
        entity=str(row["entity_key"]),
        title=row["title"],
        template=row["template"],
        header_html=row["header_html"] or "",
        footer_html=row["footer_html"] or "",
        paper_size=row["paper_size"],
        orientation=row["orientation"],
        margin_top_mm=row["margin_top_mm"],
        margin_bottom_mm=row["margin_bottom_mm"],
        margin_left_mm=row["margin_left_mm"],
        margin_right_mm=row["margin_right_mm"],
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
    tenant_name = await engine.tx.connection.fetchval(
        "SELECT name FROM core.tenant WHERE id = $1", engine.tenant_id
    )
    return build_template_context(
        document,
        format_title=str(format_row.get("title") or ""),
        entity_key=entity_key,
        template_version=int(format_row.get("template_version") or 1),
        tenant_id=engine.tenant_id,
        tenant_name=str(tenant_name or ""),
        document_version=int(document.get("version") or 1),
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
        header = await render_html_async(header_source, context) if header_source else ""
        footer = await render_html_async(footer_source, context) if footer_source else ""
    except PrintTemplateError as exc:
        raise errors.ValidationError(f"template error: {exc}") from exc
    page = page_options_from_format(format_row)
    return wrap_document_html(
        body,
        header_html=header,
        footer_html=footer,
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
        " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
        " margin_left_mm, margin_right_mm, is_default, disabled, is_system,"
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
    _check_paper(body.paper_size, body.orientation)
    await _validate_templates(body.template, body.header_html, body.footer_html)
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
            " template, header_html, footer_html, paper_size, orientation,"
            " margin_top_mm, margin_bottom_mm, margin_left_mm, margin_right_mm,"
            " is_default, disabled, is_system, template_version)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, false, 1)"
            " RETURNING id, name, entity_key, title, template, header_html, footer_html,"
            " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
            " margin_left_mm, margin_right_mm, is_default, disabled, is_system,"
            " template_version",
            UUID(ctx.tenant_id),
            f"PRINTF-{body.title}",
            body.entity,
            body.title,
            body.template,
            body.header_html,
            body.footer_html,
            body.paper_size,
            body.orientation,
            body.margin_top_mm,
            body.margin_bottom_mm,
            body.margin_left_mm,
            body.margin_right_mm,
            body.is_default,
            body.disabled,
        )
    except asyncpg.UniqueViolationError as exc:
        raise errors.ConflictError(
            f"a print format titled {body.title!r} already exists for {body.entity}"
        ) from exc
    assert row is not None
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
        "paper_size",
        "orientation",
        "margin_top_mm",
        "margin_bottom_mm",
        "margin_left_mm",
        "margin_right_mm",
        "is_default",
        "disabled",
    ):
        value = getattr(body, field)
        if value is not None:
            updates[field] = value
    if not updates:
        return _row_to_out(row)
    template_changed = any(key in updates for key in ("template", "header_html", "footer_html"))
    if template_changed:
        await _validate_templates(
            *(updates[key] for key in ("template", "header_html", "footer_html") if key in updates)
        )
    _check_paper(
        updates.get("paper_size") if "paper_size" in updates else None,
        updates.get("orientation") if "orientation" in updates else None,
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
            " paper_size, orientation, margin_top_mm, margin_bottom_mm,"
            " margin_left_mm, margin_right_mm, is_default, disabled, is_system,"
            " template_version",
            *params,
            format_id,
            UUID(ctx.tenant_id),
        )
    except asyncpg.UniqueViolationError as exc:
        raise errors.ConflictError("that title is already used for this entity") from exc
    assert updated is not None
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

    Requires ``read`` on the document's entity: ownership and record
    rules apply, and another tenant's document reads as 404. The
    permission-filtered snapshot is pinned on the job row, so the worker
    renders exactly what the caller saw. A live job for the same
    (document, format, document version, template version) is returned
    instead of rendering twice.
    """
    engine = _engine(ctx, tx, registries)
    format_row = await _load_format_or_404(tx, ctx, format_id)
    if format_row["disabled"]:
        raise errors.ConflictError("this print format is disabled")
    if body.entity != str(format_row["entity_key"]):
        raise errors.ValidationError(f"format is for {format_row['entity_key']}, not {body.entity}")
    document = await _read_document_snapshot(engine, body.entity, body.document_id)
    if not snapshot_size_ok(document):
        raise errors.ValidationError(
            f"document snapshot exceeds {MAX_SNAPSHOT_BYTES} bytes and cannot be pinned"
        )
    if not await tx.features.available("printing.render"):
        raise errors.FeatureUnavailable(
            "PDF rendering is unavailable: file storage (S3) is not configured",
            feature="printing.render",
            provider="printing",
            reason="s3_not_configured",
        )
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
