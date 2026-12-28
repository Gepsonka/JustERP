"""Printing module API routers: ``/api/v1/m/printing/...`` (issue #51).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/printing`` with the router-level auth, tenant, rate-limit and
enablement guard, so the routes below only declare their own grants
(``ARCHITECTURE.md`` §9.4, §10.6).

Format management is Tenant Admin work (``write`` on
``printing.PrintFormat``); members read. Rendering a document needs the
document's own ``read`` and ``print`` grants and nothing else — record rules and field
permissions apply through the single read path (:func:`read_document`),
so a hidden or foreign-tenant document reads as 404, and what is printed
contains exactly what the caller was allowed to see. Module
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
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.child_process import ChildBusyError, ChildError
from erp_core.db import EngineTransaction, engine_transaction_for
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import PermissionStore, require_module_allowed, require_permission
from erp_core.sdk import (
    NOW,
    EngineHandle,
    EngineRegistries,
    Increment,
    ensure_any_grant,
    get_engine_registries,
    insert,
    insert_many,
    list_documents,
    permission_bundle,
    read_document,
    update,
)
from erp_core.storage import require_stored, s3_settings_from_env
from erp_core.time_zones import local_now, read_moment, short_text, today
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from erp_printing.access import may_still_see, require_print, shown_fields
from erp_printing.batches import (
    MAX_BATCH_DOCUMENTS,
    MAX_LIST_ROWS,
    most_rows_in_time,
)
from erp_printing.documents import read_in_pages
from erp_printing.files import download_url
from erp_printing.formats import (
    ONE_DEFAULT,
    PRINT_FORMAT_KEY,
    VERSIONED,
    check_format,
    default_taken,
    load_version,
    new_format_name,
)
from erp_printing.late import LateResponse
from erp_printing.links import link_titles
from erp_printing.prints import (
    BATCH_JOB,
    PRINT_BATCH,
    PRINT_JOB,
    RENDER_JOB,
    FailureReason,
    end_overdue,
    hold_off_anonymization,
    keep_input,
    queue_print,
)
from erp_printing.rendering import clean_preview, stopped_problem, waiting_request
from erp_printing.sandbox import MAX_TEMPLATE_SIZE, PrintTemplateError, TemplateStoppedError
from erp_printing.sanitize import PREVIEW_CSP
from erp_printing.service import (
    PRINT_FORMAT,
    PRINT_LOG,
    build_template_context,
    check_size,
    load_format_for_render,
    load_theme_for_print,
    render_format_page,
    resolve_print_language,
    snapshot_company_id,
)

__all__ = ["router"]


FORMAT = PRINT_FORMAT_KEY

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

ReadFormat = Annotated[RequestContext, Depends(require_permission(FORMAT, "read"))]
WriteFormat = Annotated[RequestContext, Depends(require_permission(FORMAT, "write"))]
DeleteFormat = Annotated[RequestContext, Depends(require_permission(FORMAT, "delete"))]


async def _may_use_printing(ctx: CurrentContext, tx: TransactionContext) -> RequestContext:
    """Refuse people whose module profile blocks printing; no right on formats is needed.

    What they may print is decided by the document's own rights in the route.
    """
    await require_module_allowed(
        tx,
        PermissionStore.for_context(ctx),
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        entity_key=FORMAT,
    )
    return ctx


Printer = Annotated[RequestContext, Depends(_may_use_printing)]


async def _require_render_available(tx: TransactionContext) -> None:
    """Raise 503 when ``printing.render`` is off.

    The person reads that PDF printing is not set up. The actual cause, such as
    a missing Pango or storage, is in ``details.reason`` for the administrator.
    """
    status = await tx.features.status("printing.render")
    if status.available:
        return
    unavailable = errors.FeatureUnavailable(
        "PDF printing is not set up on this system. Ask an administrator.",
        feature="printing.render",
        provider="printing",
        reason=status.reason,
    )
    unavailable.code = "printing.jobs.error.unavailable"
    raise unavailable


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
    """Patch a format; what changes the print bumps ``template_version``."""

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
    """One print job: status now, presigned download when done.

    ``error`` is the reason of a failure, never the text of an exception.
    """

    job_id: UUID
    status: str
    entity: str
    document_id: UUID
    format_id: UUID
    format_version: int
    document_version: int
    error: FailureReason | None = None
    download_url: str | None = None
    pdf_size: int | None = None


class FieldInfo(BaseModel):
    """One template variable from the entity's compiled fields."""

    name: str
    label: str
    type: str


class FormatChoice(BaseModel):
    """One format a person can print a document with."""

    id: UUID
    title: str
    is_default: bool


class FormatVersionOut(BaseModel):
    """One immutable format version: everything that decides what a print looks like."""

    version: int
    title: str
    template: str
    header_html: str
    footer_html: str
    header_first_page_html: str
    footer_first_page_html: str
    paper_size: str
    orientation: str
    margin_top_mm: int
    margin_bottom_mm: int
    margin_left_mm: int
    margin_right_mm: int
    custom_width_mm: int | None = None
    custom_height_mm: int | None = None
    show_page_numbers: bool
    show_watermark: bool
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
    #: Left out: the default format of the entity.
    format_id: UUID | None = None


class ListRenderRequest(BaseModel):
    """Print the current list view as a table (built-in list format)."""

    entity: str = Field(min_length=1, max_length=300)
    filters: str | None = Field(default=None, max_length=20_000)
    order_by: str | None = Field(default=None, max_length=1_000)
    columns: list[str] | None = Field(default=None, max_length=50)
    limit: int = Field(default=200, ge=1, le=2000)
    title: str | None = Field(default=None, max_length=200)


class BatchOut(BaseModel):
    """One batch/list job: progress now, download when done; ``error`` as on a print job."""

    batch_id: UUID
    status: str
    entity: str
    mode: str
    total: int
    done: int
    error: FailureReason | None = None
    download_url: str | None = None
    result_size: int | None = None
    result_mime: str | None = None


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle.for_request(ctx, tx, registries)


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


async def _formats_in_use(
    tx: TransactionContext, tenant_id: UUID, entity_key: str
) -> list[asyncpg.Record]:
    """The enabled formats of an entity; the first is what a print uses by itself."""
    rows: list[asyncpg.Record] = await tx.connection.fetch(
        "SELECT id, title, is_default, template_version FROM printing.print_format"
        " WHERE tenant_id = $1 AND entity_key = $2 AND NOT disabled AND deleted_at IS NULL"
        " ORDER BY is_default DESC, modified_at DESC, id",
        tenant_id,
        entity_key,
    )
    return rows


async def _change_format(
    tx: EngineTransaction, ctx: RequestContext, format_id: UUID, values: Mapping[str, Any]
) -> Any:
    """Store changed values of a format; the write hooks keep the version."""
    try:
        updated = await update(
            tx.connection,
            PRINT_FORMAT,
            format_id,
            {**values, "modified_at": NOW, "version": Increment(1)},
            where={"deleted_at": None},
            tenant_id=UUID(ctx.tenant_id),
        )
    except asyncpg.UniqueViolationError as exc:
        if exc.constraint_name == ONE_DEFAULT:
            raise default_taken() from exc
        raise errors.ConflictError(
            f"another print format of this entity is titled {values.get('title')!r}"
        ) from exc
    if updated is None:
        raise errors.NotFound(f"unknown print format {format_id}")
    return updated


async def _read_document_snapshot(
    engine: EngineHandle, entity_key: str, document_id: UUID
) -> dict[str, Any]:
    """Load the permission-filtered snapshot (404 when hidden or foreign, 403 without the right)."""
    try:
        return await read_document(engine, entity_key, document_id)
    except (errors.NotFound, errors.PermissionDenied):
        raise
    except errors.DomainError as exc:
        raise errors.ValidationError(f"cannot print {entity_key}: {exc}") from exc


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
    await insert(
        connection,
        PRINT_LOG,
        _print_log_row(
            entity_key=entity_key,
            document_id=document_id,
            format_id=format_id,
            format_version=format_version,
            output_kind=output_kind,
            requested_by=requested_by,
        ),
        tenant_id=tenant_id,
    )


def _print_log_row(
    *,
    entity_key: str,
    document_id: UUID | None,
    format_id: UUID | None,
    format_version: int,
    output_kind: str,
    requested_by: UUID,
) -> dict[str, Any]:
    """One ``printing.print_log`` row (a fresh name per render)."""
    return {
        "name": f"PRINTLOG-{uuid.uuid4().hex}",
        "entity_key": entity_key,
        "document_id": document_id,
        "format_id": format_id,
        "format_version": format_version,
        "output_kind": output_kind,
        "requested_by": requested_by,
    }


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
    timed = {field.name for field in compiled.fields if field.type == "datetime"}
    timed |= {"created_at", "modified_at"}
    return [_with_own_times(row, timed) for row in rows[:limit]], selected


def _with_own_times(row: Mapping[str, Any], timed: set[str]) -> dict[str, Any]:
    """A list prints its values as they are, so its times get their text here."""
    return {
        name: short_text(read_moment(str(value))) if name in timed and value is not None else value
        for name, value in row.items()
    }


async def _batch_out(row: Any) -> BatchOut:
    return BatchOut(
        batch_id=row["id"],
        status=str(row["status"]),
        entity=str(row["entity_key"]),
        mode=str(row["mode"]),
        total=int(row["total"] or 0),
        done=int(row["done_count"] or 0),
        error=row["error"],
        download_url=await _download_link(row["status"], row["result_key"]),
        result_size=row["result_size"],
        result_mime=row["result_mime"],
    )


async def _download_link(status: str, key: str | None) -> str | None:
    """A link to the file of a finished print; ``None`` when the storage gives none."""
    if status != "done" or not key:
        return None
    settings = s3_settings_from_env()
    try:
        await require_stored(settings, key)
        return download_url(settings, key)
    except Exception:
        return None


async def _may_have(
    engine: EngineHandle,
    ctx: RequestContext,
    row: Any,
    document_ids: Sequence[UUID],
    *,
    columns: Sequence[str] | None = None,
) -> bool:
    """Whether the caller may know of this print: their own, or any as an admin.

    A finished one only while they may still see what its file shows.
    """
    if "Tenant Admin" not in ctx.roles and row["requested_by"] != UUID(ctx.user_id):
        return False
    return row["status"] != "done" or await may_still_see(
        engine,
        str(row["entity_key"]),
        document_ids,
        json.loads(row["shown_fields"]),
        columns=columns,
    )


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
        return today().isoformat()
    if field_type == "datetime":
        return local_now().replace(microsecond=0).isoformat()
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
    *,
    sample: bool = False,
) -> dict[str, Any]:
    if sample:
        # Made-up links have made-up titles.
        titles = {value: value for value in document.values() if isinstance(value, str)}
    else:
        titles = dict((await link_titles(engine, entity_key, [document])).by_id)
    tenant_name = await engine.tx.connection.fetchval(
        "SELECT name FROM core.tenant WHERE id = $1", engine.tenant_id
    )
    language = await resolve_print_language(
        engine.tx.connection, tenant_id=engine.tenant_id, document=document
    )
    return build_template_context(
        document,
        format_title=str(format_row.get("title") or ""),
        entity_key=entity_key,
        template_version=int(format_row.get("template_version") or 1),
        tenant_id=engine.tenant_id,
        tenant_name=str(tenant_name or ""),
        document_version=int(document.get("version") or 1),
        theme=await load_theme_for_print(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            company_id=snapshot_company_id(document),
        ),
        language=language,
        titles=titles,
        submittable=bool(format_row.get("is_submittable", True)),
    )


async def _require_format_read(engine: EngineHandle) -> None:
    await ensure_any_grant(
        await permission_bundle(engine, FORMAT), engine=engine, entity_key=FORMAT, right="read"
    )


async def _reads_formats(engine: EngineHandle) -> bool:
    """Whether the caller may see formats, and so what their templates say."""
    try:
        await _require_format_read(engine)
    except errors.PermissionDenied:
        return False
    return True


async def _page_on_screen(
    format_row: Mapping[str, Any],
    context: Mapping[str, Any],
    tenant_id: UUID,
    *,
    reads_formats: bool,
) -> str:
    """The cleaned page a person sees on the screen. Needs no database."""
    caller = waiting_request(tenant_id)
    try:
        page = await render_format_page(format_row, context, caller=caller)
        return await clean_preview(page, caller=caller)
    except (TemplateStoppedError, ChildError, ChildBusyError) as exc:
        raise stopped_problem(exc) from exc
    except PrintTemplateError as exc:
        # The technical text quotes the template; the editor shows it. The Print
        # window has a text of its own for the reason.
        said = f"template error: {exc}" if reads_formats else "this print format does not work"
        unfit = errors.ValidationError(said)
        unfit.details = {"reason": "template_error"}
        raise unfit from exc


async def _job_out(row: Any) -> JobOut:
    return JobOut(
        job_id=row["id"],
        status=row["status"],
        entity=str(row["entity_key"]),
        document_id=row["document_id"],
        format_id=row["format_id"],
        format_version=row["format_version"],
        document_version=row["document_version"],
        error=row["error"],
        download_url=await _download_link(row["status"], row["pdf_key"]),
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
    entity: Annotated[str | None, Query(max_length=300)] = None,
    include_disabled: Annotated[bool, Query()] = False,
) -> list[PrintFormatOut]:
    """List the tenant's print formats, newest first (members may read)."""
    _ = ctx
    clauses = ["deleted_at IS NULL"]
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
        f" WHERE tenant_id = $1 AND {' AND '.join(clauses)} ORDER BY modified_at DESC",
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
) -> LateResponse:
    """Create a tenant format (Tenant Admin; validates geometry and compiles)."""
    try:
        await get_compiled_entity(tx, tenant_id=UUID(ctx.tenant_id), entity_key=body.entity)
    except errors.NotFound as exc:
        raise errors.ValidationError(f"unknown entity {body.entity!r}") from exc
    return _save_checked(
        ctx, body.model_dump(), lambda saving: _insert_format(saving, ctx, body), status_code=201
    )


def _save_checked(
    ctx: RequestContext,
    values: Mapping[str, Any],
    save: Callable[[EngineTransaction], Awaitable[Any]],
    *,
    status_code: int = 200,
) -> LateResponse:
    """Check ``values`` of a format without a connection, then save in a transaction.

    The check runs in a child process. Holding a connection meanwhile, a few
    saves at once would keep all other tenants waiting (issue #522).
    """

    async def saved() -> PrintFormatOut:
        await check_format(values, tenant_id=UUID(ctx.tenant_id))
        async with engine_transaction_for(
            user_id=ctx.user_id, tenant_id=ctx.tenant_id, principal_type=ctx.principal_type
        ) as tx:
            row = await save(tx)
        return _row_to_out(row)

    return LateResponse(saved, status_code=status_code)


async def _insert_format(
    tx: EngineTransaction, ctx: RequestContext, body: PrintFormatCreate
) -> Any:
    try:
        return await insert(
            tx.connection,
            PRINT_FORMAT,
            {
                "name": new_format_name(),
                "entity_key": body.entity,
                "title": body.title,
                "template": body.template,
                "header_html": body.header_html,
                "footer_html": body.footer_html,
                "header_first_page_html": body.header_first_page_html,
                "footer_first_page_html": body.footer_first_page_html,
                "paper_size": body.paper_size,
                "orientation": body.orientation,
                "margin_top_mm": body.margin_top_mm,
                "margin_bottom_mm": body.margin_bottom_mm,
                "margin_left_mm": body.margin_left_mm,
                "margin_right_mm": body.margin_right_mm,
                "custom_width_mm": body.custom_width_mm,
                "custom_height_mm": body.custom_height_mm,
                "show_page_numbers": body.show_page_numbers,
                "show_watermark": body.show_watermark,
                "is_default": body.is_default,
                "disabled": body.disabled,
                "is_system": False,
                "template_version": 1,
            },
            tenant_id=UUID(ctx.tenant_id),
        )
    except asyncpg.UniqueViolationError as exc:
        if exc.constraint_name == ONE_DEFAULT:
            raise default_taken() from exc
        raise errors.ConflictError(
            f"a print format titled {body.title!r} already exists for {body.entity}"
        ) from exc


@router.get(
    "/formats/fields",
    response_model=list[FieldInfo],
    summary="Template variables for an entity",
    operation_id="printing_format_fields",
)
async def format_fields(
    ctx: ReadFormat,
    tx: TransactionContext,
    entity: Annotated[str, Query(min_length=1, max_length=300)],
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
    "/formats/choices",
    response_model=list[FormatChoice],
    summary="Formats the caller can print with",
    operation_id="printing_format_choices",
)
async def format_choices(
    ctx: Printer,
    tx: TransactionContext,
    registries: RegistriesContext,
    entity: Annotated[str, Query(max_length=300)],
    document_id: Annotated[UUID | None, Query()] = None,
) -> list[FormatChoice]:
    """The formats in use for ``entity``, the default first, for a Print button.

    Empty without the ``print`` right on the entity, or on the document when
    ``document_id`` is given: the button then has nothing to offer. Reading
    print formats is not needed; the templates stay out of the answer.
    """
    engine = _engine(ctx, tx, registries)
    try:
        await require_print(engine, entity, document_id=document_id)
    except errors.PermissionDenied:
        return []
    return [
        FormatChoice(id=row["id"], title=row["title"], is_default=row["is_default"])
        for row in await _formats_in_use(tx, engine.tenant_id, entity)
    ]


@router.get(
    "/formats/{format_id}",
    response_model=PrintFormatOut,
    summary="Get a print format",
    operation_id="printing_get_format",
)
async def get_format(ctx: ReadFormat, tx: TransactionContext, format_id: UUID) -> PrintFormatOut:
    """Get one format (404 for another tenant's row: the read is tenant-scoped)."""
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
) -> PrintFormatOut | LateResponse:
    """Patch a format; what changes the print becomes a new version (renders pin it)."""
    row = await _load_format_or_404(tx, ctx, format_id)
    updates = {
        name: value
        for name in (*VERSIONED, "is_default", "disabled")
        if (value := getattr(body, name)) is not None
    }
    if not updates:
        return _row_to_out(row)
    to_check = dict(updates)
    if "paper_size" in updates:
        to_check = {
            "custom_width_mm": row["custom_width_mm"],
            "custom_height_mm": row["custom_height_mm"],
            **updates,
        }
    return _save_checked(
        ctx, to_check, lambda saving: _change_format(saving, ctx, format_id, updates)
    )


@router.delete(
    "/formats/{format_id}",
    status_code=204,
    summary="Delete a print format",
    operation_id="printing_delete_format",
)
async def delete_format(ctx: DeleteFormat, tx: TransactionContext, format_id: UUID) -> Response:
    """Delete a tenant format (module formats: disable or copy, never delete)."""
    await _load_format_or_404(tx, ctx, format_id)
    await update(
        tx.connection,
        PRINT_FORMAT,
        format_id,
        {"deleted_at": NOW, "modified_at": NOW},
        tenant_id=UUID(ctx.tenant_id),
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
    ctx: Printer,
    tx: TransactionContext,
    registries: RegistriesContext,
    format_id: UUID,
    body: PreviewRequest,
) -> LateResponse:
    """Render HTML for the editor preview (sanitised, with a strict CSP).

    Pass ``document_id`` for real data (the document's ``read`` grant
    applies; hidden rows read as 404) or ``sample: true`` for generated
    placeholder data. Who may read formats may preview, disabled ones too: the
    editor edits them before re-enabling. So may who may print the document,
    for they see the same page on paper, but not with a disabled format.
    Rendering stops when the caller hangs up.
    """
    engine = _engine(ctx, tx, registries)
    reads_formats = await _reads_formats(engine)
    if body.document_id is None:
        await _require_format_read(engine)
    elif not reads_formats:
        await require_print(engine, body.entity, document_id=body.document_id)
    format_row = await _load_format_or_404(tx, ctx, format_id)
    if format_row["disabled"] and not reads_formats:
        raise errors.ConflictError("this print format is disabled")
    if body.entity != str(format_row["entity_key"]):
        raise errors.ValidationError(f"format is for {format_row['entity_key']}, not {body.entity}")
    sample = body.document_id is None and body.sample
    if body.document_id is not None:
        document = await _read_document_snapshot(engine, body.entity, body.document_id)
    elif sample:
        document = await _sample_document(tx, UUID(ctx.tenant_id), body.entity)
    else:
        raise errors.ValidationError("preview needs document_id or sample: true")
    context = await _template_context(engine, format_row, body.entity, document, sample=sample)

    async def preview() -> PreviewResponse:
        return PreviewResponse(
            html=await _page_on_screen(
                format_row, context, engine.tenant_id, reads_formats=reads_formats
            )
        )

    return LateResponse(preview)


@router.post(
    "/formats/{format_id}/render",
    response_model=JobOut,
    status_code=202,
    summary="Render a document to PDF",
    operation_id="printing_render_document",
)
async def render_document(
    ctx: Printer,
    tx: TransactionContext,
    registries: RegistriesContext,
    format_id: UUID,
    body: RenderRequest,
) -> JobOut:
    """Enqueue a PDF render (idempotent per document, format and versions).

    Requires ``read`` and ``print`` on the document's entity: ownership
    and record rules apply, and another tenant's document reads as 404.
    What the caller may see of the document waits apart from the job until
    the worker made the file, then it is deleted; the job keeps no values.
    The caller's own live job for the same document, format, versions and
    readable fields is returned instead of rendering twice; one that waited
    too long is given up first. Queuing writes the print log (``pdf``).
    """
    engine = _engine(ctx, tx, registries)
    format_row = await _load_format_or_404(tx, ctx, format_id)
    if format_row["disabled"]:
        raise errors.ConflictError("this print format is disabled")
    if body.entity != str(format_row["entity_key"]):
        raise errors.ValidationError(f"format is for {format_row['entity_key']}, not {body.entity}")
    tenant_id = UUID(ctx.tenant_id)
    await hold_off_anonymization(tx.connection, tenant_id=tenant_id)
    document = await _read_document_snapshot(engine, body.entity, body.document_id)
    await require_print(engine, body.entity, document_id=body.document_id)
    check_size(document)
    await _require_render_available(tx)
    titles = await link_titles(engine, body.entity, [document])
    document_version = int(document.get("version") or 1)
    format_version = int(format_row["template_version"] or 1)
    same = {
        "entity_key": body.entity,
        "document_id": body.document_id,
        "format_id": format_id,
        "document_version": document_version,
        "format_version": format_version,
        "requested_by": UUID(ctx.user_id),
        "shown_fields": json.dumps(shown_fields([document]) + titles.shown),
    }
    existing = await _live_job(tx, tenant_id, same)
    if existing is not None and await end_overdue(
        tx.connection, PRINT_JOB, tenant_id=tenant_id, print_id=existing["id"]
    ):
        existing = None
    if existing is not None and await _lost(existing):
        # Or everybody would get the lost file again until the document changes.
        await update(
            tx.connection,
            PRINT_JOB,
            existing["id"],
            {"status": "failed", "error": "no_file", "modified_at": NOW},
            tenant_id=tenant_id,
        )
        existing = None
    if existing is not None:
        return await _job_out(existing)
    try:
        row = await insert(
            tx.connection,
            PRINT_JOB,
            {
                **same,
                # The record API shows a job to its owner.
                "owner_id": UUID(ctx.user_id),
                "name": f"PRINTJOB-{body.document_id.hex[:8]}-{uuid.uuid4().hex}",
                "status": "queued",
            },
            tenant_id=tenant_id,
        )
    except asyncpg.UniqueViolationError:
        existing = await _live_job(tx, tenant_id, same)
        assert existing is not None
        return await _job_out(existing)
    await keep_input(
        tx.connection,
        tenant_id=tenant_id,
        print_id=row["id"],
        content={"rows": [document], "titles": titles.by_id},
    )
    await queue_print(tx.connection, RENDER_JOB, print_id=row["id"], tenant_id=tenant_id)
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
    return await _job_out(row)


async def _lost(job: Any) -> bool:
    """Whether the storage no longer has the file of a finished print."""
    if job["status"] != "done":
        return False
    try:
        await require_stored(s3_settings_from_env(), str(job["pdf_key"]))
    except errors.NotFound:
        return True
    except errors.ServiceUnavailable:  # It may be there.
        return False
    return False


async def _live_job(tx: TransactionContext, tenant_id: UUID, same: Mapping[str, Any]) -> Any:
    """The job a repeated request would only repeat, or ``None``."""
    return await tx.connection.fetchrow(
        "SELECT id, status, entity_key, document_id, format_id, format_version,"
        " document_version, error, pdf_key, pdf_size FROM printing.print_job"
        " WHERE tenant_id = $1 AND entity_key = $2 AND document_id = $3"
        " AND format_id = $4 AND document_version = $5 AND format_version = $6"
        " AND requested_by = $7 AND shown_fields = $8::jsonb"
        " AND status IN ('queued', 'rendering', 'done') AND deleted_at IS NULL",
        tenant_id,
        same["entity_key"],
        same["document_id"],
        same["format_id"],
        same["document_version"],
        same["format_version"],
        same["requested_by"],
        same["shown_fields"],
    )


@router.get(
    "/jobs/{job_id}",
    response_model=JobOut,
    summary="Print job status",
    operation_id="printing_get_job",
)
async def get_job(
    ctx: Printer, tx: TransactionContext, registries: RegistriesContext, job_id: UUID
) -> JobOut:
    """Job status with a presigned download when done (own jobs, admins all).

    A finished job is found only by who may still read and print what the
    file shows.
    """
    row = await tx.connection.fetchrow(
        "SELECT id, status, entity_key, document_id, format_id, format_version,"
        " document_version, error, pdf_key, pdf_size, requested_by, shown_fields"
        " FROM printing.print_job WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        job_id,
        UUID(ctx.tenant_id),
    )
    if row is None or not await _may_have(
        _engine(ctx, tx, registries), ctx, row, [row["document_id"]]
    ):
        raise errors.NotFound(f"unknown print job {job_id}")
    return await _job_out(row)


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
        f"SELECT version_number AS version, {', '.join(VERSIONED)}, created_at"
        " FROM printing.print_format_version"
        " WHERE tenant_id = $1 AND format_id = $2 AND deleted_at IS NULL"
        " ORDER BY version_number DESC",
        UUID(ctx.tenant_id),
        format_id,
    )
    return [FormatVersionOut(**dict(row)) for row in rows]


@router.post(
    "/formats/{format_id}/restore",
    response_model=PrintFormatOut,
    summary="Restore a version as new",
    operation_id="printing_restore_version",
)
async def restore_version(
    ctx: WriteFormat, tx: TransactionContext, format_id: UUID, body: RestoreRequest
) -> LateResponse:
    """Copy an old version into the format as a new version (history kept).

    Everything a version holds comes back, the title too: when another format
    of the entity has that title by now, the answer is a 409.
    """
    await _load_format_or_404(tx, ctx, format_id)
    try:
        version = await load_version(
            tx.connection,
            tenant_id=UUID(ctx.tenant_id),
            format_id=format_id,
            version=body.version,
        )
    except LookupError as exc:
        raise errors.NotFound(f"unknown version {body.version} for format {format_id}") from exc
    values = {name: version[name] for name in VERSIONED}
    return _save_checked(ctx, values, lambda saving: _change_format(saving, ctx, format_id, values))


@router.post(
    "/formats/{format_id}/html",
    response_model=HtmlResponse,
    summary="Printable HTML for browser printing",
    operation_id="printing_format_html",
)
async def format_html(
    ctx: Printer,
    tx: TransactionContext,
    registries: RegistriesContext,
    format_id: UUID,
    body: RenderRequest,
) -> LateResponse:
    """Full HTML for browser print (logged as ``html``; sanitised preview CSP).

    Requires ``read`` and ``print`` on the document: the same snapshot the
    worker would pin renders here, so the browser sees exactly what the
    PDF would contain. The log is written first, as for a PDF, so it also has a
    page that then could not be made.
    """
    engine = _engine(ctx, tx, registries)
    format_row = await _load_format_or_404(tx, ctx, format_id)
    if format_row["disabled"]:
        raise errors.ConflictError("this print format is disabled")
    if body.entity != str(format_row["entity_key"]):
        raise errors.ValidationError(f"format is for {format_row['entity_key']}, not {body.entity}")
    document = await _read_document_snapshot(engine, body.entity, body.document_id)
    await require_print(engine, body.entity, document_id=body.document_id)
    context = await _template_context(engine, format_row, body.entity, document)
    reads_formats = await _reads_formats(engine)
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

    async def page() -> HtmlResponse:
        return HtmlResponse(
            html=await _page_on_screen(
                format_row, context, engine.tenant_id, reads_formats=reads_formats
            )
        )

    return LateResponse(page)


@router.get(
    "/logs",
    response_model=list[PrintLogOut],
    summary="Print log (Tenant Admin)",
    operation_id="printing_list_logs",
)
async def list_logs(
    ctx: WriteFormat,
    tx: TransactionContext,
    entity: Annotated[str | None, Query(max_length=300)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[PrintLogOut]:
    """Who printed or previewed what, with which format+version (admins)."""
    _ = ctx
    clauses = ["deleted_at IS NULL"]
    params: list[Any] = [UUID(ctx.tenant_id)]
    if entity:
        clauses.append("entity_key = $2")
        params.append(entity)
    rows = await tx.connection.fetch(
        "SELECT id, entity_key, document_id, format_id, format_version,"
        " output_kind, requested_by, created_at FROM printing.print_log"
        f" WHERE tenant_id = $1 AND {' AND '.join(clauses)}"
        f" ORDER BY created_at DESC LIMIT {int(limit)}",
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
    ctx: Printer,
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
    await require_print(engine, body.entity)
    if body.mode if hasattr(body, "mode") else False:  # pragma: no cover - guard
        raise errors.ValidationError("unknown list mode")
    if body.columns is not None and len(body.columns) > 50:
        raise errors.ValidationError("at most 50 columns per list print")
    await _require_render_available(tx)
    tenant_id = UUID(ctx.tenant_id)
    await hold_off_anonymization(tx.connection, tenant_id=tenant_id)
    rows, columns = await _collect_list_rows(
        engine,
        body.entity,
        filters=body.filters,
        order_by=body.order_by,
        columns=body.columns,
        limit=body.limit,
    )
    titles = await link_titles(engine, body.entity, rows)
    batch = await insert(
        tx.connection,
        PRINT_BATCH,
        {
            "name": f"PRINTBATCH-{uuid.uuid4().hex}",
            "entity_key": body.entity,
            "format_id": None,
            "format_version": 1,
            "mode": "list",
            "status": "queued",
            "total": len(rows),
            "done_count": 0,
            "document_ids": [UUID(str(row["id"])) for row in rows],
            "shown_fields": json.dumps(shown_fields(rows) + titles.shown),
            "list_columns": json.dumps(columns),
            "requested_by": UUID(ctx.user_id),
        },
        tenant_id=tenant_id,
    )
    await keep_input(
        tx.connection,
        tenant_id=tenant_id,
        print_id=batch["id"],
        content={
            "title": body.title or body.entity,
            "rows": rows,
            "titles": titles.by_id,
            "links": titles.fields,
        },
    )
    await queue_print(tx.connection, BATCH_JOB, print_id=batch["id"], tenant_id=tenant_id)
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
    return await _batch_out(batch)


@router.post(
    "/batches/render",
    response_model=BatchOut,
    status_code=202,
    summary="Batch print many documents",
    operation_id="printing_render_batch",
)
async def render_batch(
    ctx: Printer,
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
    including in batches. ``format_id`` picks an enabled format of the
    entity; without it the default prints. An id given twice prints once.
    Bounded by ``MAX_BATCH_DOCUMENTS`` (500).
    """
    if body.mode not in ("combined", "zip"):
        raise errors.ValidationError(f"invalid mode {body.mode!r}: expected 'combined' or 'zip'")
    if len(body.document_ids) > MAX_BATCH_DOCUMENTS:
        raise errors.ValidationError(
            f"batch has {len(body.document_ids)} documents"
            f" (at most {MAX_BATCH_DOCUMENTS}): split the selection"
        )
    engine = _engine(ctx, tx, registries)
    await require_print(engine, body.entity)
    formats = await _formats_in_use(tx, engine.tenant_id, body.entity)
    if not formats:
        raise errors.ConflictError(f"no enabled print format for {body.entity}")
    chosen = (
        formats[0]
        if body.format_id is None
        else next((row for row in formats if row["id"] == body.format_id), None)
    )
    if chosen is None:
        raise errors.NotFound(f"unknown print format {body.format_id}")
    await _require_render_available(tx)
    tenant_id = UUID(ctx.tenant_id)
    await hold_off_anonymization(tx.connection, tenant_id=tenant_id)
    snapshots: list[dict[str, Any]] = []
    size = 0
    document_ids = list(dict.fromkeys(body.document_ids))
    max_rows = most_rows_in_time(len(document_ids))
    async for page in read_in_pages(engine, body.entity, document_ids, max_rows=max_rows):
        for snapshot in page:
            size = check_size(snapshot, before=size)
        snapshots += page
    titles = await link_titles(engine, body.entity, snapshots)
    format_id: UUID = chosen["id"]
    format_version = int(chosen["template_version"] or 1)
    batch = await insert(
        tx.connection,
        PRINT_BATCH,
        {
            "name": f"PRINTBATCH-{uuid.uuid4().hex}",
            "entity_key": body.entity,
            "format_id": format_id,
            "format_version": format_version,
            "mode": body.mode,
            "status": "queued",
            "total": len(snapshots),
            "done_count": 0,
            "document_ids": document_ids,
            "shown_fields": json.dumps(shown_fields(snapshots) + titles.shown),
            "list_columns": "[]",
            "requested_by": UUID(ctx.user_id),
        },
        tenant_id=tenant_id,
    )
    await keep_input(
        tx.connection,
        tenant_id=tenant_id,
        print_id=batch["id"],
        content={"rows": snapshots, "titles": titles.by_id},
    )
    await queue_print(tx.connection, BATCH_JOB, print_id=batch["id"], tenant_id=tenant_id)
    log_rows: list[dict[str, Any]] = []
    for snapshot in snapshots:
        snapshot_id = snapshot.get("id")
        try:
            parsed_id = UUID(str(snapshot_id)) if snapshot_id else None
        except ValueError:
            parsed_id = None
        log_rows.append(
            _print_log_row(
                entity_key=body.entity,
                document_id=parsed_id,
                format_id=format_id,
                format_version=format_version,
                output_kind="pdf",
                requested_by=UUID(ctx.user_id),
            )
        )
    await insert_many(tx.connection, PRINT_LOG, log_rows, tenant_id=tenant_id)
    return await _batch_out(batch)


@router.get(
    "/batches/{batch_id}",
    response_model=BatchOut,
    summary="Batch job status",
    operation_id="printing_get_batch",
)
async def get_batch(
    ctx: Printer, tx: TransactionContext, registries: RegistriesContext, batch_id: UUID
) -> BatchOut:
    """Batch progress with a presigned download when done (own jobs, admins all).

    A finished batch is found only by who may still read and print all of it.
    """
    row = await tx.connection.fetchrow(
        "SELECT id, status, entity_key, mode, total, done_count, error,"
        " result_key, result_size, result_mime, requested_by,"
        " document_ids, shown_fields, list_columns"
        " FROM printing.print_batch WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        batch_id,
        UUID(ctx.tenant_id),
    )
    if row is None or not await _may_have(
        _engine(ctx, tx, registries),
        ctx,
        row,
        row["document_ids"],
        columns=json.loads(row["list_columns"]) if row["mode"] == "list" else None,
    ):
        raise errors.NotFound(f"unknown print batch {batch_id}")
    return await _batch_out(row)
