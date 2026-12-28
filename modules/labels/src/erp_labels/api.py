"""Label API: ``/api/v1/m/labels/...`` (issue #90).

Stock and the raw template rows are ordinary entities, edited through the
generic resource routes. The routes here add what those cannot do: shipped
templates merged with the tenant's changes, previews, and print jobs.

Who may do what:

- printing needs ``print`` on ``labels.LabelTemplate`` and ``read`` and
  ``print`` on every printed document;
- editing templates needs ``write`` (``create`` for the first change of a
  shipped one) on ``labels.LabelTemplate``;
- a file is only for the person who printed it, and only while that person
  may still read what is on it. Whoever may edit templates sees the log of
  everybody, without the files.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.permissions import can, require_permission
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries, permission_bundle
from erp_core.sdk.files import hold_off_erasure
from erp_core.storage import (
    get_s3_client,
    presigned_get_url,
    require_stored,
    s3_settings_from_env,
)
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from erp_labels.data import (
    MAX_COPIES,
    Reader,
    enabled_modules,
    list_all,
    may_print,
    still_readable,
)
from erp_labels.jobs import CONTENT_TYPES, MODULE, insert_job
from erp_labels.layout import DOTS_PER_MM, layout_label
from erp_labels.model import Definition, LocalText, parse_definition
from erp_labels.offer import offered_entities, offered_fields
from erp_labels.service import (
    MAX_LABELS,
    MAX_ROWS,
    RowRequest,
    check_output,
    issue_json,
    prepare,
    preview_png,
    sample_values,
)
from erp_labels.shipped import shipped_templates
from erp_labels.store import (
    LABEL_TEMPLATE,
    Template,
    load_stock,
    load_template,
    load_templates,
    save_template,
)

__all__ = ["router"]

router = APIRouter()

Registries = Annotated[EngineRegistries, Depends(get_engine_registries)]
MayRead = Annotated[RequestContext, Depends(require_permission(LABEL_TEMPLATE, "read"))]
MayPrint = Annotated[RequestContext, Depends(require_permission(LABEL_TEMPLATE, "print"))]
MayEdit = Annotated[RequestContext, Depends(require_permission(LABEL_TEMPLATE, "write"))]

#: The link in a download answer works this long.
_LINK_SECONDS = 300
_DOCUMENTS_SHOWN = 5
#: Prints of one person that wait at the same time. A few requests at the very
#: same moment can pass together; the point is that nobody queues hundreds.
_MAX_WAITING = 10

Language = Annotated[str, Query(max_length=35)]
EntityKey = Annotated[str, Field(min_length=3, max_length=200)]


def _engine(ctx: CurrentContext, tx: TransactionContext, registries: Registries) -> EngineHandle:
    return EngineHandle.for_request(ctx, tx, registries)


Engine = Annotated[EngineHandle, Depends(_engine)]


# -- Shapes ---------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TemplateOut(BaseModel):
    """A template in a list."""

    key: str
    title: LocalText
    entity: str
    #: Shipped by a module; ``changed`` when the tenant changed it.
    shipped: bool
    changed: bool
    disabled: bool
    #: One label per line of the document instead of one per document.
    per_row: bool
    problem: str | None = None
    #: Whether the caller may print labels of this entity at all. A rule for
    #: own documents counts as yes; the document itself decides later.
    can_print: bool


class TemplateDetail(TemplateOut):
    """A template with its content, for the editor."""

    definition: Definition
    #: The tenant's row: delete it (generic API) to delete or reset.
    row_id: UUID | None = None
    version: int | None = None
    orphans: list[str] = Field(default_factory=list)


class TemplateIn(_Body):
    """Save a template. ``title`` and ``entity`` of a shipped one are fixed."""

    title: Annotated[str, Field(min_length=1, max_length=200)]
    entity: EntityKey
    definition: dict[str, Any]
    disabled: bool = False
    version: int | None = None


class EntityOut(BaseModel):
    """A document type a template can be made for."""

    key: str
    label: str


class FieldOut(BaseModel):
    """A field a template can show."""

    path: str
    label: str
    type: str


class FieldsOut(BaseModel):
    """What the editor offers for an entity."""

    #: Tables of the document that can give one label per row.
    tables: list[FieldOut]
    fields: list[FieldOut]


class IssueOut(BaseModel):
    """A problem with one element; ``error`` prevents printing."""

    code: str
    level: Literal["error", "warning"]
    element: str
    params: dict[str, str] = Field(default_factory=dict)
    #: Index of the row it belongs to.
    row: int | None = None


class PreviewOut(BaseModel):
    """A label as a picture (base64 PNG, one pixel per dot) with its problems."""

    image: str
    width_mm: float
    height_mm: float
    issues: list[IssueOut]
    #: Fields the template uses and the caller may not read.
    hidden: list[str] = Field(default_factory=list)
    #: ``True`` when the values are made up.
    sample: bool = False


class EditorPreviewIn(_Body):
    """Preview unsaved work in the editor."""

    entity: EntityKey
    definition: dict[str, Any]
    stock_id: UUID
    dpi: Literal[203, 300] = 203
    #: Without it the newest document the caller can print is taken.
    document_id: UUID | None = None


class RowsIn(_Body):
    """Which documents to print: a selection, or a list with its filters."""

    entity: EntityKey
    template: Annotated[str, Field(max_length=200)]
    document_ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_ROWS)] | None = None
    filters: Annotated[str, Field(max_length=20_000)] | None = None
    order_by: Annotated[str, Field(max_length=1000)] | None = None


class RowOut(BaseModel):
    """One printable row with the suggested number of copies."""

    document_id: UUID
    row_id: UUID | None = None
    title: str
    copies: int


class RowsOut(BaseModel):
    """The rows and the limits the dialog has to keep."""

    rows: list[RowOut]
    max_copies: int = MAX_COPIES
    max_labels: int = MAX_LABELS


class RowIn(_Body):
    """One row to print."""

    document_id: UUID
    row_id: UUID | None = None
    copies: Annotated[int, Field(ge=1, le=MAX_COPIES)] = 1


class PrintIn(_Body):
    """What to print, on what and how."""

    entity: EntityKey
    template: Annotated[str, Field(max_length=200)]
    stock_id: UUID
    format: Literal["pdf", "zpl"] = "pdf"
    dpi: Literal[203, 300] | None = None
    #: First free label of a partly used sheet, counted row by row.
    start: Annotated[int, Field(ge=1, le=1200)] = 1
    rows: Annotated[list[RowIn], Field(min_length=1, max_length=MAX_ROWS)]


class PrintPreviewIn(PrintIn):
    """The same request; ``show`` is the index of the row to draw."""

    show: Annotated[int, Field(ge=0)] = 0


class JobDocument(BaseModel):
    """A printed document the caller may read."""

    id: UUID
    title: str


class JobOut(BaseModel):
    """One print: its status, and the log entry of it."""

    id: UUID
    status: Literal["queued", "rendering", "done", "failed"]
    entity: str
    template: LocalText
    stock: str
    format: Literal["pdf", "zpl"]
    dpi: int | None = None
    labels: int
    document_count: int
    documents: list[JobDocument] = Field(default_factory=list)
    requested_by: str
    created_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    #: The caller printed it, so the caller may download it.
    own: bool
    size: int | None = None


class FileOut(BaseModel):
    """A short-lived link to the finished file."""

    url: str
    filename: str


# -- Templates ------------------------------------------------------------------


async def _summary(engine: EngineHandle, template: Template) -> dict[str, Any]:
    return {
        "key": template.key,
        "title": template.title,
        "entity": template.entity,
        "shipped": template.shipped,
        "changed": template.shipped and template.row_id is not None,
        "disabled": template.disabled,
        "per_row": bool(template.definition.rows),
        "problem": template.problem,
        "can_print": await _can_print(engine, template.entity),
    }


async def _can_print(engine: EngineHandle, entity: str) -> bool:
    own = {"owner_id": str(engine.user_id)}
    for key in (LABEL_TEMPLATE, entity):
        if not may_print(engine, await permission_bundle(engine, key), key, own):
            return False
    return True


async def _detail(engine: EngineHandle, template: Template) -> TemplateDetail:
    return TemplateDetail(
        **await _summary(engine, template),
        definition=template.definition,
        row_id=template.row_id,
        version=template.version,
        orphans=template.orphans,
    )


@router.get("/templates")
async def list_templates(
    _ctx: MayRead, engine: Engine, entity: str | None = None
) -> list[TemplateOut]:
    """Label templates, shipped ones included; ``entity`` narrows them."""
    return [
        TemplateOut(**await _summary(engine, item))
        for item in await load_templates(engine, entity=entity)
    ]


@router.get("/templates/{key}")
async def get_template(_ctx: MayRead, engine: Engine, key: str) -> TemplateDetail:
    """One template with its content; the tenant's changes are applied."""
    return await _detail(engine, await load_template(engine, key))


@router.post("/templates", status_code=201)
async def create_template(_ctx: MayEdit, engine: Engine, body: TemplateIn) -> TemplateDetail:
    """Create a template of the tenant's own."""
    return await _detail(engine, await _save(engine, None, body))


@router.put("/templates/{key}")
async def update_template(
    _ctx: MayEdit, engine: Engine, key: str, body: TemplateIn
) -> TemplateDetail:
    """Save a template. Of a shipped one only the differences are kept."""
    return await _detail(engine, await _save(engine, key, body))


async def _save(engine: EngineHandle, key: str | None, body: TemplateIn) -> Template:
    return await save_template(
        engine,
        key=key,
        title=body.title,
        entity=body.entity,
        definition=parse_definition(body.definition),
        disabled=body.disabled,
        version=body.version,
    )


@router.get("/entities")
async def list_entities(
    _ctx: MayRead, engine: Engine, language: Language = "en"
) -> list[EntityOut]:
    """The document types a template can be made for, named in ``language``."""
    return [
        EntityOut(key=key, label=label) for key, label in await offered_entities(engine, language)
    ]


@router.get("/fields")
async def list_fields(
    _ctx: MayEdit, engine: Engine, entity: str, rows: str | None = None, language: Language = "en"
) -> FieldsOut:
    """The fields a template for ``entity`` can show, linked documents included."""
    offered = await offered_fields(engine, entity, rows=rows, language=language)
    return FieldsOut(
        tables=[FieldOut(path=path, label=text, type=kind) for path, text, kind in offered.tables],
        fields=[FieldOut(path=path, label=text, type=kind) for path, text, kind in offered.fields],
    )


@router.post("/templates/preview")
async def preview_template(_ctx: MayEdit, engine: Engine, body: EditorPreviewIn) -> PreviewOut:
    """Draw unsaved work with the newest document, or with made-up values."""
    definition = parse_definition(body.definition)
    _, stock = await load_stock(engine, body.stock_id)
    scale = DOTS_PER_MM[body.dpi]
    reader = Reader(engine, modules=await enabled_modules(engine))
    document_id = body.document_id
    if document_id is None:
        document_id = await _newest(engine, reader, body.entity)
    row = None
    if document_id is not None:
        rows = await reader.rows(body.entity, definition, [document_id])
        row = rows[0] if rows else None
    values = row.values if row else sample_values(definition, await reader.language_of({}))
    label = await asyncio.to_thread(layout_label, definition, stock, values, dots_per_mm=scale)
    issues = [*(row.issues if row else []), *label.issues]
    return PreviewOut(
        image=await preview_png(label, body.dpi),
        width_mm=label.width,
        height_mm=label.height,
        issues=[IssueOut(**issue_json(issue)) for issue in issues],
        hidden=sorted(reader.hidden),
        sample=row is None,
    )


async def _newest(engine: EngineHandle, reader: Reader, entity: str) -> UUID | None:
    """The latest document the caller may read and print, if there is one."""
    shape = await reader.entity(entity)
    if shape is None:
        raise errors.NotFound(f"Unknown entity {entity!r}")
    try:
        documents = await list_all(
            engine, entity, names=["id", "owner_id"], order_by="-modified_at", limit=1
        )
    except errors.PermissionDenied:
        return None
    for document in documents[:1]:
        if may_print(engine, shape.bundle, entity, document):
            return UUID(str(document["id"]))
    return None


# -- Printing -------------------------------------------------------------------


async def _template_for(engine: EngineHandle, key: str, entity: str) -> Template:
    template = await load_template(engine, key)
    if template.entity != entity or template.disabled:
        raise errors.NotFound(f"No label template {key!r} for {entity}")
    return template


@router.post("/rows")
async def list_rows(_ctx: MayPrint, engine: Engine, body: RowsIn) -> RowsOut:
    """The labels a selection or a filtered list would give, with quantities."""
    template = await _template_for(engine, body.template, body.entity)
    ids: Sequence[UUID]
    if body.document_ids is not None:
        ids = list(dict.fromkeys(body.document_ids))
    else:
        found = await list_all(
            engine,
            body.entity,
            filters=body.filters,
            names=["id"],
            order_by=body.order_by,
            limit=MAX_ROWS,
        )
        ids = [UUID(str(item["id"])) for item in found]
    reader = Reader(engine, modules=await enabled_modules(engine))
    rows = await reader.rows(body.entity, template.definition, ids) if len(ids) <= MAX_ROWS else []
    if len(ids) > MAX_ROWS or len(rows) > MAX_ROWS:
        raise errors.ValidationError(
            f"more than {MAX_ROWS} different labels: narrow the list with a filter",
            code="labels.error.too_many_rows",
            params={"limit": MAX_ROWS},
        )
    return RowsOut(
        rows=[
            RowOut(
                document_id=row.document_id,
                row_id=row.row_id,
                title=row.title,
                copies=row.quantity,
            )
            for row in rows
        ]
    )


@router.post("/preview")
async def preview_print(_ctx: MayPrint, engine: Engine, body: PrintPreviewIn) -> PreviewOut:
    """Draw one row of a print and check all of them."""
    template = await _template_for(engine, body.template, body.entity)
    _, stock = await load_stock(engine, body.stock_id, to_print=True)
    check_output(stock, body.format, body.dpi, body.start)
    dpi = body.dpi or 300
    prepared = await prepare(
        engine,
        entity=body.entity,
        definition=template.definition,
        stock=stock,
        dots_per_mm=DOTS_PER_MM[dpi] if body.format == "zpl" else None,
        requested=[RowRequest(**row.model_dump()) for row in body.rows],
        show=body.show,
    )
    label = prepared.shown
    return PreviewOut(
        image=await preview_png(label, dpi),
        width_mm=label.width,
        height_mm=label.height,
        issues=[IssueOut(**issue_json(issue, row)) for row, issue in prepared.problems],
        hidden=sorted(prepared.reader.hidden),
    )


def _unavailable(reason: str) -> errors.FeatureUnavailable:
    return errors.FeatureUnavailable(
        f"Labels cannot be printed: {reason}",
        feature="labels.print",
        provider="labels",
        reason=reason,
    )


async def _check_waiting(engine: EngineHandle) -> None:
    """Keep one person from filling the queue all tenants share."""
    waiting = await engine.tx.connection.fetchval(
        "SELECT count(*) FROM labels.print_job WHERE tenant_id = $1 AND requested_by = $2"
        " AND status = 'queued' AND deleted_at IS NULL",
        engine.tenant_id,
        engine.user_id,
    )
    if waiting >= _MAX_WAITING:
        raise errors.ConflictError(
            f"{waiting} of your prints are still waiting",
            code="labels.error.too_many_waiting",
            params={"count": waiting},
        )


@router.post("/jobs", status_code=202)
async def print_labels(
    _ctx: MayPrint, tx: TransactionContext, engine: Engine, body: PrintIn
) -> JobOut:
    """Queue a print. Everything is read and checked now, as the caller."""
    status = await tx.features.status("labels.print")
    if not status.available:
        raise _unavailable(str(status.reason))
    await _check_waiting(engine)
    await hold_off_erasure(tx.connection, tenant_id=engine.tenant_id, module=MODULE)
    template = await _template_for(engine, body.template, body.entity)
    stock_title, stock = await load_stock(engine, body.stock_id, to_print=True)
    check_output(stock, body.format, body.dpi, body.start)
    dpi = body.dpi if body.format == "zpl" else None
    prepared = await prepare(
        engine,
        entity=body.entity,
        definition=template.definition,
        stock=stock,
        dots_per_mm=DOTS_PER_MM[dpi] if dpi else None,
        requested=[RowRequest(**row.model_dump()) for row in body.rows],
    )
    problems = [(row, issue) for row, issue in prepared.problems if issue.level == "error"]
    if problems:
        row, issue = problems[0]
        raise errors.ValidationError(
            f"{len(problems)} label(s) cannot be printed, first {prepared.rows[row].title}:"
            f" {issue.code}",
            code="labels.error.not_printable",
            params={"count": len(problems), "title": prepared.rows[row].title},
            field_errors=[
                {"field": f"rows.{row}", "message": f"{issue.element}: {issue.code}"}
                for row, issue in problems[:50]
            ],
        )
    title = template.title if isinstance(template.title, str) else template.title.get("en", "")
    job_id = await insert_job(
        tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        values={
            "entity_key": body.entity,
            "document_ids": list(dict.fromkeys(row.document_id for row in body.rows)),
            "sources": {
                key: {"ids": sorted(source["ids"]), "fields": sorted(source["fields"])}
                for key, source in prepared.reader.sources.items()
            },
            "template_key": template.key,
            "template_title": title or template.key,
            "stock_title": stock_title,
            "format": body.format,
            "dpi": dpi,
            "label_count": sum(prepared.copies),
            "pinned": {
                "definition": template.definition.model_dump(mode="json"),
                "stock": stock.model_dump(mode="json"),
                "start": body.start,
                "rows": [
                    {"values": row.values, "copies": copies}
                    for row, copies in zip(prepared.rows, prepared.copies, strict=True)
                ],
            },
        },
    )
    return await _job(engine, job_id)


#: Every log query starts here; the first parameter is the tenant.
_JOBS = (
    "SELECT j.id, j.status, j.entity_key, j.template_key, j.template_title, j.stock_title,"
    " j.format, j.dpi, j.label_count, j.document_ids, j.requested_by, j.created_at,"
    " j.finished_at, j.error, j.result_size, u.display_name"
    ' FROM labels.print_job AS j LEFT JOIN core."user" AS u ON u.id = j.requested_by'
    " WHERE j.tenant_id = $1 AND j.deleted_at IS NULL"
)


async def _sees_everything(engine: EngineHandle) -> bool:
    bundle = await permission_bundle(engine, LABEL_TEMPLATE)
    return can(
        bundle,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=LABEL_TEMPLATE,
        right="write",
    )


async def _job_out(engine: EngineHandle, rows: Sequence[Any]) -> list[JobOut]:
    """Log rows for the caller: documents by name only where it may read them."""
    reader = Reader(engine, modules=await enabled_modules(engine))
    wanted: dict[str, list[str]] = {}
    for row in rows:
        ids = [str(item) for item in row["document_ids"][:_DOCUMENTS_SHOWN]]
        wanted.setdefault(row["entity_key"], []).extend(ids)
    titles = {key: await reader.titles(key, ids) for key, ids in wanted.items()}
    shipped = shipped_templates()
    return [
        JobOut(
            id=row["id"],
            status=row["status"],
            entity=row["entity_key"],
            template=shipped[row["template_key"]].title
            if row["template_key"] in shipped
            else row["template_title"],
            stock=row["stock_title"],
            format=row["format"],
            dpi=row["dpi"],
            labels=row["label_count"],
            document_count=len(row["document_ids"]),
            documents=[
                JobDocument(id=item, title=titles[row["entity_key"]][str(item)])
                for item in row["document_ids"][:_DOCUMENTS_SHOWN]
                if str(item) in titles[row["entity_key"]]
            ],
            requested_by=row["display_name"] or "",
            created_at=row["created_at"],
            finished_at=row["finished_at"],
            error=row["error"],
            own=row["requested_by"] == engine.user_id,
            size=row["result_size"],
        )
        for row in rows
    ]


@router.get("/jobs")
async def list_jobs(
    _ctx: MayPrint,
    engine: Engine,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[JobOut]:
    """The print log, newest first; ``before`` continues a longer list.

    The caller's own prints, or everybody's for those who manage templates.
    """
    rows = await engine.tx.connection.fetch(
        f"{_JOBS}"
        " AND ($2::uuid IS NULL OR j.requested_by = $2)"
        " AND ($3::timestamptz IS NULL OR j.created_at < $3)"
        " ORDER BY j.created_at DESC, j.id DESC LIMIT $4",
        engine.tenant_id,
        None if await _sees_everything(engine) else engine.user_id,
        before,
        limit,
    )
    return await _job_out(engine, rows)


async def _job(engine: EngineHandle, job_id: UUID) -> JobOut:
    row = await engine.tx.connection.fetchrow(
        f"{_JOBS} AND j.id = $2",
        engine.tenant_id,
        job_id,
    )
    if row is None or (
        row["requested_by"] != engine.user_id and not await _sees_everything(engine)
    ):
        raise errors.NotFound("Label print job not found")
    return (await _job_out(engine, [row]))[0]


@router.get("/jobs/{job_id}")
async def get_job(_ctx: MayPrint, engine: Engine, job_id: UUID) -> JobOut:
    """One print and its status."""
    return await _job(engine, job_id)


@router.get("/jobs/{job_id}/file")
async def get_file(_ctx: MayPrint, engine: Engine, job_id: UUID) -> FileOut:
    """A link to the finished file, for the person who printed it.

    The rights are checked again: when the person may no longer read or
    print something on the labels, the file is as good as gone.
    """
    row = await engine.tx.connection.fetchrow(
        "SELECT entity_key, sources, format, result_key, created_at FROM labels.print_job"
        " WHERE tenant_id = $1 AND id = $2 AND requested_by = $3 AND status = 'done'"
        " AND deleted_at IS NULL",
        engine.tenant_id,
        job_id,
        engine.user_id,
    )
    if row is None or not await still_readable(
        engine,
        modules=await enabled_modules(engine),
        entity_key=row["entity_key"],
        sources=json.loads(row["sources"]),
    ):
        raise errors.NotFound("Label file not found")
    settings = s3_settings_from_env()
    if not settings.endpoint_url or not settings.bucket:
        raise _unavailable("file storage (S3) is not configured")
    await require_stored(settings, row["result_key"])
    filename = f"labels-{row['created_at']:%Y%m%d-%H%M%S}.{row['format']}"
    url = presigned_get_url(
        get_s3_client(settings),
        settings.bucket,
        row["result_key"],
        expires_in=_LINK_SECONDS,
        content_type=CONTENT_TYPES[row["format"]],
        download_filename=filename,
    )
    return FileOut(url=url, filename=filename)
