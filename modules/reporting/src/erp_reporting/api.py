"""Reporting module API routers: ``/api/v1/m/reporting/...`` (issue #53).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/reporting`` with the router-level auth, tenant, rate-limit
and enablement guard, plus the stable ``api_prefix``
(``/api/v1/reporting``), so the routes below only declare their own
grants (``ARCHITECTURE.md`` §9.4, §10.6).

Saved reports and dashboards are plain entities (``reporting.Report``,
``reporting.Dashboard``): creation, sharing and the list views flow
through the generic resource API. This router owns execution:

- ``POST /run/builder`` and ``POST /run/query/{key}`` run ad-hoc
  payloads inline (previews, small tables);
- ``POST /run/report/{id}`` runs a saved report inline;
- ``POST /runs`` enqueues a long report or export (always a job row)
  and needs the ``export`` right on every record type the report shows;
- ``GET /runs/{id}`` polls the status, ``GET /runs/{id}/download``
  hands out the short-lived S3 link (requester or Tenant Admin, like
  the transfer downloads — everyone else, and whoever lost a right the
  file needs, reads the id as 404);
- ``GET /reports/query`` lists the registered query reports;
- ``POST /reports/validate`` checks a builder definition or query
  pointer before saving;
- ``POST /dashboards/{id}/run`` renders every widget with the
  VIEWER's permissions (a shared dashboard shows each viewer only the
  rows they may read).
"""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries
from erp_core.sdk.http import json_body
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from erp_reporting import access as _access
from erp_reporting import builder as _builder
from erp_reporting import query_reports as _queries
from erp_reporting import service as _service
from erp_reporting.exports import CONTENT_TYPES, download_url_for_run
from erp_reporting.language import reader_language
from erp_reporting.service import DASHBOARD
from erp_reporting.sources import REPORT

__all__ = ["router"]

#: Roles that may download another user's finished run (issue #52 pattern).
_TENANT_ADMIN_ROLE = "Tenant Admin"

router = APIRouter()

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

ReadReport = Annotated[RequestContext, Depends(require_permission(REPORT, "read"))]
ReadDashboard = Annotated[RequestContext, Depends(require_permission(DASHBOARD, "read"))]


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


async def _language(request: Request, ctx: CurrentContext, tx: TransactionContext) -> str:
    """The language the caller reads (see :func:`reader_language`)."""
    return await reader_language(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        accept_language=request.headers.get("accept-language"),
    )


# ---------------------------------------------------------------------------
# Query catalog
# ---------------------------------------------------------------------------


@router.get("/reports/query")
async def list_query_reports(
    ctx: ReadReport,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """List the registered query reports the caller may run.

    Reports whose ``allowed_roles`` exclude the caller are omitted
    entirely (like a hidden saved report reads 404): the catalog
    leaks no titles, parameters or columns to unrunnable roles.
    """
    del tx, registries
    reports = _queries.discover_query_reports()
    visible = [
        report
        for report in sorted(reports.values(), key=lambda item: item.key)
        if not set(ctx.roles).isdisjoint(report.allowed_roles)
    ]
    return JSONResponse(
        content={
            "reports": [
                {
                    "key": report.key,
                    "title": report.title,
                    "module": report.module,
                    "entity": report.entity,
                    "scope": report.scope,
                    "reads": list(report.reads),
                    "description": report.description,
                    "parameters": [
                        {
                            "name": param.name,
                            "type": param.type,
                            "required": param.required,
                            "default": param.default,
                        }
                        for param in report.parameters
                    ],
                    "columns": list(report.columns),
                    "allowed_roles": list(report.allowed_roles),
                }
                for report in visible
            ]
        }
    )


@router.post("/reports/validate")
async def validate_report_definition(
    request: Request,
    ctx: ReadReport,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Check a builder definition or query pointer before saving (no run)."""
    body = await json_body(request)
    kind = body.get("kind", "builder")
    if kind == "builder":
        entity_key = body.get("entity_key")
        if not isinstance(entity_key, str) or not entity_key:
            raise errors.ValidationError(
                "Builder reports need an 'entity_key'",
                field_errors=[{"field": "entity_key", "message": "entity_key is required"}],
            )
        definition = body.get("definition")
        cleaned = _builder.validate_builder_definition(definition)
        engine = _engine(ctx, tx, registries)
        # NOTE: fail fast on unknown entities and unreadable fields without
        # running: the read gate plus a zero-row probe through the same
        # compiled path the run uses.
        probe = dict(cleaned, limit=1)
        if probe.get("group_by") is not None and not probe.get("measures"):
            probe["measures"] = [{"measure": "count"}]
        await _builder.run_builder(engine, entity_key, probe)
        return JSONResponse(content={"ok": True, "kind": "builder"})
    if kind == "query":
        query_name = body.get("query_name")
        if not isinstance(query_name, str) or not query_name:
            raise errors.ValidationError(
                "Query reports need a 'query_name'",
                field_errors=[{"field": "query_name", "message": "query_name is required"}],
            )
        report = _queries.load_query_report(query_name)
        return JSONResponse(content={"ok": True, "kind": "query", "entity": report.entity})
    raise errors.ValidationError(
        f"Invalid kind {kind!r}: must be one of builder, query",
        field_errors=[{"field": "kind", "message": "must be one of builder, query"}],
    )


# ---------------------------------------------------------------------------
# Inline runs (previews, small tables)
# ---------------------------------------------------------------------------


@router.post("/run/builder")
async def run_builder_report(
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Run an ad-hoc builder definition as the caller (rules apply)."""
    body = await json_body(request)
    entity_key = body.get("entity")
    if not isinstance(entity_key, str) or not entity_key:
        raise errors.ValidationError(
            "Builder runs need an 'entity'",
            field_errors=[{"field": "entity", "message": "entity is required"}],
        )
    engine = _engine(ctx, tx, registries)
    payload = await _service.run_now(
        engine,
        entity_key=entity_key,
        definition=body.get("definition"),
        language=await _language(request, ctx, tx),
    )
    return JSONResponse(content=payload)


@router.post("/run/query/{key:path}")
async def run_query_report(
    key: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Run a query report inline as the caller (wrapper applies)."""
    body = await json_body(request)
    engine = _engine(ctx, tx, registries)
    payload = await _service.run_now(
        engine,
        query_name=key,
        params=body.get("params"),
        language=await _language(request, ctx, tx),
    )
    return JSONResponse(content=payload)


@router.post("/run/report/{report_id}")
async def run_saved_report(
    report_id: UUID,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Run a saved report inline as the caller (viewer permissions apply)."""
    body = await json_body(request)
    engine = _engine(ctx, tx, registries)
    payload = await _service.run_now(
        engine,
        report_id=report_id,
        params=body.get("params"),
        language=await _language(request, ctx, tx),
    )
    return JSONResponse(content=payload)


# ---------------------------------------------------------------------------
# Jobs: long reports and exports
# ---------------------------------------------------------------------------


@router.post("/runs", status_code=202)
async def create_report_run(
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Enqueue a long report or export (always a job row, status poll)."""
    body = await json_body(request)
    engine = _engine(ctx, tx, registries)
    report_id = body.get("report_id")
    claimed = await _service.create_run(
        engine,
        kind=str(body.get("kind", "run")),
        format=str(body.get("format", "csv")),
        report_id=report_id,
        query_name=body.get("query_name"),
        entity_key=str(body.get("entity_key", "")),
        params=body.get("params") if isinstance(body.get("params"), dict) else {},
        definition=body.get("definition") if isinstance(body.get("definition"), dict) else None,
        language=await _language(request, ctx, tx),
    )
    return JSONResponse(
        status_code=202,
        content={"run_id": str(claimed.id), "status": "pending", "kind": claimed.kind},
    )


async def _visible_run(engine: EngineHandle, run_id: UUID) -> dict[str, Any]:
    """Load a run row the caller may see (requester or Tenant Admin)."""
    row = await engine.tx.connection.fetchrow(
        "SELECT * FROM reporting.report_run WHERE id = $1 AND tenant_id = $2",
        run_id,
        engine.tenant_id,
    )
    if row is None:
        raise errors.NotFound(
            f"Unknown report run {run_id}", code="not_found", params={"run": str(run_id)}
        )
    is_requester = (
        row["requested_by"] is not None and UUID(str(row["requested_by"])) == engine.user_id
    )
    if not is_requester and _TENANT_ADMIN_ROLE not in engine.roles:
        # NOTE: foreign run ids read as 404 (never 403): the id space
        # must not leak which runs exist in another user's queue.
        raise errors.NotFound(
            f"Unknown report run {run_id}", code="not_found", params={"run": str(run_id)}
        )
    return {**dict(row), "expired": _service.run_expired(dict(row))}


async def _available(engine: EngineHandle, row: dict[str, Any]) -> bool:
    """Whether the run has a finished file that the caller may still have."""
    return (
        not row["expired"]
        and row["status"] == "done"
        and bool(row["result_key"])
        and await _access.may_still_see(engine, row)
    )


@router.get("/runs/{run_id}")
async def report_run_status(
    run_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Poll one report run (status, size, error when failed).

    ``found_rows`` is more than ``total_rows`` when the file was cut off.

    ``available`` says whether the caller can fetch the file now: not once it
    expired, or shows something they may not have any more.
    """
    engine = _engine(ctx, tx, registries)
    row = await _visible_run(engine, run_id)
    available = await _available(engine, row)
    return JSONResponse(
        content={
            "run_id": str(row["id"]),
            "status": row["status"],
            "kind": row["kind"],
            "format": row["format"],
            "total_rows": row["total_rows"],
            "found_rows": row["found_rows"],
            "result_size": row["result_size"] if not row["expired"] else None,
            "error": row["error"],
            "expired": row["expired"],
            "available": available,
        }
    )


@router.get("/runs/{run_id}/download")
async def download_report_run(
    run_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Hand out the short-lived S3 link for a finished run.

    Only to its requester or a Tenant Admin, and only while they may still
    export what it shows; everything else is a 404.
    """
    from erp_core.storage import s3_settings_from_env

    engine = _engine(ctx, tx, registries)
    row = await _visible_run(engine, run_id)
    if not await _available(engine, row):
        raise errors.NotFound(
            f"Unknown report run {run_id}", code="not_found", params={"run": str(run_id)}
        )
    filename, content_type = CONTENT_TYPES.get(
        str(row["format"]), ("report", "application/octet-stream")
    )
    url = download_url_for_run(
        s3_settings_from_env(),
        str(row["result_key"]),
        filename=filename,
        content_type=content_type,
    )
    return JSONResponse(content={"download_url": url})


# ---------------------------------------------------------------------------
# Dashboards
# ---------------------------------------------------------------------------


@router.get("/dashboards/{dashboard_id}")
async def get_dashboard(
    dashboard_id: UUID,
    ctx: ReadDashboard,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Load a dashboard the caller may read (layout validated on render)."""
    from erp_core.sdk import read_document

    engine = _engine(ctx, tx, registries)
    dashboard = await read_document(engine, DASHBOARD, dashboard_id)
    _service.check_dashboard_visible(engine, dashboard)
    return JSONResponse(content=json.loads(json.dumps(dashboard, default=str)))


@router.post("/dashboards/{dashboard_id}/run")
async def run_dashboard(
    dashboard_id: UUID,
    request: Request,
    ctx: ReadDashboard,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Render every widget with the VIEWER's permissions (live runs).

    Each widget executes through the same run path as the report viewer,
    so a dashboard shared with someone shows only what that viewer may
    read; a widget whose source the viewer cannot read fails
    individually (``{"error": ...}``) without hiding the other widgets.
    """
    from erp_core.sdk import read_document

    engine = _engine(ctx, tx, registries)
    dashboard = await read_document(engine, DASHBOARD, dashboard_id)
    rendered = await _service.run_dashboard_widgets(
        engine, dashboard, language=await _language(request, ctx, tx)
    )
    return JSONResponse(content={"dashboard_id": str(dashboard_id), "widgets": rendered})
