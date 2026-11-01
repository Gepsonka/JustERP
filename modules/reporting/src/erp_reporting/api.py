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
- ``POST /runs`` enqueues a long report or export (always a job row);
- ``GET /runs/{id}`` polls the status, ``GET /runs/{id}/download``
  hands out the short-lived S3 link (requester or Tenant Admin, like
  the transfer downloads — everyone else reads the id as 404);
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

from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.common import _json_body
from erp_api.resource.compiled import EngineHandle
from erp_core import errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.permissions import require_permission
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from erp_reporting import builder as _builder
from erp_reporting import query_reports as _queries
from erp_reporting import service as _service

__all__ = ["router"]

REPORT = "reporting.Report"
DASHBOARD = "reporting.Dashboard"
RUN = "reporting.ReportRun"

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
    body = await _json_body(request)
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
    body = await _json_body(request)
    entity_key = body.get("entity")
    if not isinstance(entity_key, str) or not entity_key:
        raise errors.ValidationError(
            "Builder runs need an 'entity'",
            field_errors=[{"field": "entity", "message": "entity is required"}],
        )
    engine = _engine(ctx, tx, registries)
    payload = await _service.run_now(
        engine, entity_key=entity_key, definition=body.get("definition")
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
    body = await _json_body(request)
    engine = _engine(ctx, tx, registries)
    payload = await _service.run_now(engine, query_name=key, params=body.get("params"))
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
    body = await _json_body(request)
    engine = _engine(ctx, tx, registries)
    payload = await _service.run_now(engine, report_id=report_id, params=body.get("params"))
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
    body = await _json_body(request)
    engine = _engine(ctx, tx, registries)
    report_id = body.get("report_id")
    claimed = await _service.create_run(
        engine,
        kind=str(body.get("kind", "run")),
        format=str(body.get("format", "csv")),
        report_id=UUID(str(report_id)) if report_id is not None else None,
        query_name=body.get("query_name"),
        entity_key=str(body.get("entity_key", "")),
        params=body.get("params") if isinstance(body.get("params"), dict) else {},
        definition=body.get("definition") if isinstance(body.get("definition"), dict) else None,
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
    return dict(row)


@router.get("/runs/{run_id}")
async def report_run_status(
    run_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Poll one report run (status, size, error when failed)."""
    engine = _engine(ctx, tx, registries)
    row = await _visible_run(engine, run_id)
    return JSONResponse(
        content={
            "run_id": str(row["id"]),
            "status": row["status"],
            "kind": row["kind"],
            "format": row["format"],
            "total_rows": row["total_rows"],
            "result_size": row["result_size"],
            "error": row["error"],
        }
    )


@router.get("/runs/{run_id}/download")
async def download_report_run(
    run_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Hand out the short-lived S3 link for a finished run (requester only)."""
    from erp_core.storage import s3_settings_from_env

    from erp_reporting.exports import download_url_for_run

    engine = _engine(ctx, tx, registries)
    row = await _visible_run(engine, run_id)
    if row["status"] != "done" or not row["result_key"]:
        raise errors.NotFound(
            f"Unknown report run {run_id}", code="not_found", params={"run": str(run_id)}
        )
    filenames = {"csv": "report.csv", "xlsx": "report.xlsx", "pdf": "report.pdf"}
    content_types = {
        "csv": "text/csv",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf",
    }
    url = download_url_for_run(
        s3_settings_from_env(),
        str(row["result_key"]),
        filename=filenames.get(str(row["format"]), "report"),
        content_type=content_types.get(str(row["format"]), "application/octet-stream"),
    )
    return JSONResponse(content={"download_url": url})


# ---------------------------------------------------------------------------
# Dashboards
# ---------------------------------------------------------------------------


_WIDGET_KINDS: frozenset[str] = frozenset({"number", "bar", "line", "pie"})


def _validate_dashboard_layout(layout: Any) -> list[dict[str, Any]]:
    """Validate a dashboard layout (widget ids unique, sources exclusive)."""
    if not isinstance(layout, dict):
        raise errors.ValidationError(
            "Dashboard layout must be an object",
            field_errors=[{"field": "layout", "message": "layout must be an object"}],
        )
    widgets = layout.get("widgets", [])
    if not isinstance(widgets, list) or len(widgets) > 24:
        raise errors.ValidationError(
            "Dashboard layout needs a 'widgets' list of at most 24",
            field_errors=[{"field": "layout", "message": "at most 24 widgets"}],
        )
    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for widget in widgets:
        if not isinstance(widget, dict):
            raise errors.ValidationError(
                "Dashboard widgets must be objects",
                field_errors=[{"field": "layout", "message": "widgets must be objects"}],
            )
        wid = widget.get("id")
        if not isinstance(wid, str) or not wid or wid in seen:
            raise errors.ValidationError(
                "Dashboard widgets need unique string ids",
                field_errors=[{"field": "layout", "message": "widget ids must be unique"}],
            )
        seen.add(wid)
        if widget.get("kind") not in _WIDGET_KINDS:
            raise errors.ValidationError(
                f"Invalid widget kind {widget.get('kind')!r}: must be number, bar, line or pie",
                field_errors=[{"field": "layout", "message": "unknown widget kind"}],
            )
        sources = [
            bool(widget.get("report_id")),
            bool(widget.get("query_name")),
            bool(widget.get("definition")),
        ]
        if sum(sources) != 1:
            raise errors.ValidationError(
                "A widget binds exactly one of report_id, query_name or definition",
                field_errors=[{"field": "layout", "message": "exactly one widget source"}],
            )
        if widget.get("definition") is not None and not isinstance(widget.get("entity_key"), str):
            raise errors.ValidationError(
                "Ad-hoc widgets need an 'entity_key'",
                field_errors=[{"field": "layout", "message": "entity_key is required"}],
            )
        cleaned.append(
            {
                "id": wid,
                "title": str(widget.get("title", "")),
                "kind": widget.get("kind"),
                "report_id": widget.get("report_id"),
                "query_name": widget.get("query_name"),
                "entity_key": widget.get("entity_key", ""),
                "definition": widget.get("definition"),
                "params": widget.get("params") if isinstance(widget.get("params"), dict) else {},
                "label_column": widget.get("label_column", "label"),
                "value_column": widget.get("value_column", "value"),
                "x": widget.get("x", 0),
                "y": widget.get("y", 0),
                "w": widget.get("w", 6),
                "h": widget.get("h", 4),
            }
        )
    return cleaned


@router.get("/dashboards/{dashboard_id}")
async def get_dashboard(
    dashboard_id: UUID,
    ctx: ReadDashboard,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Load a dashboard the caller may read (layout validated on render)."""
    from erp_api.resource.read import read_document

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
    from erp_api.resource.read import read_document

    body = await _json_body(request)
    _ = body
    engine = _engine(ctx, tx, registries)
    dashboard = await read_document(engine, DASHBOARD, dashboard_id)
    _service.check_dashboard_visible(engine, dashboard)
    layout = dashboard.get("layout") or {}
    if isinstance(layout, str):
        layout = json.loads(layout)
    widgets = _validate_dashboard_layout(layout)
    rendered: list[dict[str, Any]] = []
    for widget in widgets:
        try:
            if widget["report_id"] is not None:
                payload = await _service.run_now(
                    engine,
                    report_id=UUID(str(widget["report_id"])),
                    params=dict(widget["params"]),
                )
            elif widget["query_name"] is not None:
                payload = await _service.run_now(
                    engine,
                    query_name=str(widget["query_name"]),
                    params=dict(widget["params"]),
                )
            else:
                payload = await _service.run_now(
                    engine,
                    entity_key=str(widget["entity_key"]),
                    definition=dict(widget["definition"] or {}),
                    params=dict(widget["params"]),
                )
            rendered.append(
                {
                    "id": widget["id"],
                    "title": widget["title"],
                    "kind": widget["kind"],
                    "result": payload,
                    "error": None,
                }
            )
        except (errors.NotFound, errors.PermissionDenied, errors.ValidationError) as exc:
            rendered.append(
                {
                    "id": widget["id"],
                    "title": widget["title"],
                    "kind": widget["kind"],
                    "result": None,
                    "error": str(exc),
                }
            )
    return JSONResponse(content={"dashboard_id": str(dashboard_id), "widgets": rendered})
