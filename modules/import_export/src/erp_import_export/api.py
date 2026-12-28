"""HTTP routes for CSV/XLSX import and export (issue #52).

Moved into the optional ``import_export`` module (issue #223): the routes
below are relative — the module registers this router, and the API mounts
it at the stable ``api_prefix`` (``/api/v1/import_export``) plus the
default module mount (``/api/v1/m/import_export``).

Import is a two-call flow: ``POST /import/{entity}`` stores the upload
and returns a preview (detected columns, suggested mapping, how numbers and
dates are read, converted sample rows, dry-run validation); ``POST
.../{job}/preview`` answers it again for another mapping or another way of
writing, and ``POST .../{job}/run`` executes the confirmed mapping through the
single write path. Export is
``POST /export/{entity}`` (columns, the list's current filters and
ordering, format, row cap) with a ``.../{job}/download`` finish.
A job and its files are there for the requester (or a Tenant Admin);
everyone else, and whoever names another record type, reads the id as 404
(:mod:`erp_import_export.access`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext, allow_service_accounts
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries
from erp_core.sdk.http import field_labels, json_body
from erp_core.sdk.language import choice_labels, reader_language
from erp_core.sdk.written import DATE_ORDERS, DECIMAL_SIGNS
from fastapi import Depends, File, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter

from erp_import_export import limits, service
from erp_import_export.cells import Writing
from erp_import_export.mapping import Reader

#: Module router with paths relative to the mount point (``ARCHITECTURE.md``
#: §10.6): authentication, tenant scoping, rate limits and the per-tenant
#: enablement guard come from the mount itself, so routes only declare
#: their own permission grants.
router = APIRouter()


RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle.for_request(ctx, tx, registries)


def _writing(body: Mapping[str, Any]) -> Writing:
    """How the caller says that the numbers and dates of the file are written."""
    ways: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("decimal_sign", DECIMAL_SIGNS),
        ("date_order", DATE_ORDERS),
    )
    for name, known in ways:
        if body.get(name) is not None and body[name] not in known:
            offered = " or ".join(repr(way) for way in known)
            raise errors.ValidationError(
                f"Import '{name}' must be {offered}",
                field_errors=[{"field": name, "message": f"must be {offered}"}],
            )
    return Writing(body.get("decimal_sign"), body.get("date_order"))


def _column_mapping(body: Mapping[str, Any]) -> dict[str, str | None]:
    mapping = body.get("column_mapping")
    if not isinstance(mapping, dict):
        raise errors.ValidationError(
            "Import needs a 'column_mapping' object",
            field_errors=[{"field": "column_mapping", "message": "this field is required"}],
        )
    return {str(k): (str(v) if v is not None else None) for k, v in mapping.items()}


async def _reader(
    request: Request, engine: EngineHandle, entity: str, writing: Writing | None = None
) -> Reader:
    """The caller, with the words of their screens for ``entity``."""
    language = await reader_language(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        accept_language=request.headers.get("accept-language"),
    )
    return Reader(
        language=language,
        labels=await field_labels(request, engine, entity),
        choices=await choice_labels(engine, entity, language=language),
        writing=writing or Writing(),
    )


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
@router.post(
    "/import/{entity}",
    status_code=201,
    responses={
        400: {"description": "Unreadable file, too large, or unknown entity"},
        403: {"description": "The caller may not create these records"},
        404: {"description": "Unknown entity"},
    },
)
async def preview_import_file(
    entity: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    request: Request,
    file: Annotated[UploadFile, File(...)],
) -> JSONResponse:
    """Store one CSV/XLSX upload and return its validation preview (§20)."""
    engine = _engine(ctx, tx, registries)
    data = await file.read()
    preview = await service.preview_import(
        engine,
        entity,
        file.filename or "upload.csv",
        bytes(data),
        reader=await _reader(request, engine, entity),
    )
    return JSONResponse(status_code=201, content=preview)


@router.post(
    "/import/{entity}/{job_id}/preview",
    responses={
        400: {"description": "Bad mapping or way of writing, or the import already ran"},
        403: {"description": "The caller may not create these records"},
        404: {"description": "Unknown import"},
    },
)
async def preview_import_again(
    entity: str,
    job_id: UUID,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Read the stored upload again, with another mapping or way of writing.

    Takes ``column_mapping``, ``decimal_sign`` and ``date_order`` as the run does.
    A way that is left out is suggested, from the file or from the caller's
    language. Nothing is written.
    """
    body = await json_body(request)
    column_mapping = _column_mapping(body)
    engine = _engine(ctx, tx, registries)
    return JSONResponse(
        content=await service.preview_again(
            engine,
            entity,
            job_id,
            reader=await _reader(request, engine, entity, _writing(body)),
            column_mapping=column_mapping,
        )
    )


@router.post(
    "/import/{entity}/{job_id}/run",
    responses={
        400: {
            "description": "Bad mapping or options, the file contradicts itself,"
            " or the import already ran"
        },
        403: {"description": "The caller may no longer create or change these records"},
        404: {"description": "Unknown import"},
        409: {
            "description": "A row conflicts (atomic import), the import is running already,"
            " or data is being anonymized"
        },
    },
)
async def run_import_job(
    entity: str,
    job_id: UUID,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Run the confirmed import through the single write path (§20).

    ``decimal_sign`` (``,`` or ``.``) and ``date_order`` (``ymd``, ``dmy`` or
    ``mdy``) say how the file is written. Without them only ``1234.56`` and ISO
    dates are read, and any other number or date is an error of its row.
    """
    body = await json_body(request)
    column_mapping = _column_mapping(body)
    key_field = body.get("key_field")
    if key_field is not None and not isinstance(key_field, str):
        raise errors.ValidationError(
            "Import 'key_field' must be a string",
            field_errors=[{"field": "key_field", "message": "must be a string"}],
        )
    engine = _engine(ctx, tx, registries)
    result = await service.run_import(
        engine,
        entity,
        job_id,
        reader=await _reader(request, engine, entity, _writing(body)),
        column_mapping=column_mapping,
        mode=str(body.get("mode", "create")),
        key_field=key_field,
        on_missing=str(body.get("on_missing", "error")),
        on_error=str(body.get("on_error", "collect")),
        atomic=bool(body.get("atomic", False)),
    )
    return JSONResponse(content=result)


@router.get(
    "/import/{entity}/{job_id}",
    responses={404: {"description": "Unknown import"}},
)
async def import_job_status(
    entity: str,
    job_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Poll one import job (progress rows while running, summary when done).

    ``available`` says whether the caller can download its error report now.
    """
    engine = _engine(ctx, tx, registries)
    return JSONResponse(
        content=await service.job_status(engine, job_id, kind="import", entity_key=entity)
    )


@router.get(
    "/import/{entity}/{job_id}/errors",
    responses={404: {"description": "Unknown import, no error report, or rights lost since"}},
)
async def import_error_report(
    entity: str,
    job_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Download the failed-rows CSV (original values plus row/field/message)."""
    engine = _engine(ctx, tx, registries)
    name, content_type, data = await service.download_result(
        engine, job_id, kind="import", entity_key=entity
    )
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
@router.post(
    "/export/{entity}",
    status_code=201,
    responses={
        400: {"description": "Bad columns, filters, format or limit"},
        403: {"description": "The caller may not export these records"},
        404: {"description": "Unknown entity"},
        409: {"description": "Personal data is being anonymized; try again"},
    },
)
@allow_service_accounts
async def start_export_job(
    entity: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Export the list's current view as a finished-file job (§18)."""
    body = await json_body(request)
    columns = body.get("columns")
    if columns is not None and (
        not isinstance(columns, list) or not all(isinstance(item, str) for item in columns)
    ):
        raise errors.ValidationError(
            "Export 'columns' must be a list of field names",
            field_errors=[{"field": "columns", "message": "must be a list of field names"}],
        )
    filters = body.get("filters")
    if isinstance(filters, dict):
        filters = json.dumps(filters)
    if filters is not None and not isinstance(filters, str):
        raise errors.ValidationError(
            "Export 'filters' must be the list filter DSL as a JSON string",
            field_errors=[{"field": "filters", "message": "must be a JSON string"}],
        )
    order_by = body.get("order_by")
    if order_by is not None and not isinstance(order_by, str):
        raise errors.ValidationError(
            "Export 'order_by' must be a string",
            field_errors=[{"field": "order_by", "message": "must be a string"}],
        )
    # A bool is an int to Python, but no number of rows.
    limit = body.get("limit")
    if limit is None:
        limit = limits.EXPORT_DEFAULT_ROWS
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise errors.ValidationError(
            "Export 'limit' must be a whole number",
            field_errors=[{"field": "limit", "message": "must be a whole number"}],
        )
    engine = _engine(ctx, tx, registries)
    result = await service.start_export(
        engine,
        entity,
        columns=list(columns) if columns is not None else None,
        filters=filters,
        order_by=order_by,
        file_format=str(body.get("format", "csv")),
        limit=limit,
    )
    return JSONResponse(status_code=201, content=result)


@router.get(
    "/export/{entity}/{job_id}",
    responses={404: {"description": "Unknown export"}},
)
@allow_service_accounts
async def export_job_status(
    entity: str,
    job_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Poll one export job (done carries the row count and truncation flag).

    ``available`` says whether the caller can download the file now: not once
    it expired, or shows something they may not have any more.
    """
    engine = _engine(ctx, tx, registries)
    return JSONResponse(
        content=await service.job_status(engine, job_id, kind="export", entity_key=entity)
    )


@router.get(
    "/export/{entity}/{job_id}/download",
    responses={404: {"description": "Unknown export, not finished, expired, or rights lost since"}},
)
@allow_service_accounts
async def export_download(
    entity: str,
    job_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Download a finished export (the requester or a Tenant Admin only).

    Whoever may not export or read everything in it any more gets a 404.
    """
    engine = _engine(ctx, tx, registries)
    name, content_type, data = await service.download_result(
        engine, job_id, kind="export", entity_key=entity
    )
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
