"""Saved-report and run orchestration (issue #53, ARCHITECTURE.md §18).

The API creates a ``reporting.report_run`` row plus the outbox wake-up
event in the same transaction; the worker (``jobs.py``) claims the row,
re-runs the report with the REQUESTER's recorded identity, renders
CSV/XLSX into S3, and notifies through ``notifications.send`` with
``fallback="skip"``. Small table runs answer inline through
:func:`run_now`; every export goes through a run row.

A report never carries its own access rules: saved rows, dashboards and
runs are tenant-owned and shareable, but every execution funnels into
``builder.run_builder`` or ``query_reports.run_query_report`` with the
caller's engine handle, so permission levels and record rules apply
exactly as in the list view.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from erp_core import errors

from erp_reporting import builder as _builder
from erp_reporting import query_reports as _queries
from erp_reporting.exports import (
    EXPORT_EVENT_TYPE,
    EXPORT_MAX_ROWS,
    ExportFile,
    render_csv,
    render_xlsx,
)

__all__ = [
    "RenderedRun",
    "RunState",
    "claim_run",
    "create_run",
    "execute_run_payload",
    "fail_run",
    "finish_run",
    "notify_run_done",
    "resolve_saved_report",
    "run_now",
]

logger = logging.getLogger(__name__)

REPORT = "reporting.Report"
DASHBOARD = "reporting.Dashboard"
RUN = "reporting.ReportRun"

KINDS: frozenset[str] = frozenset({"run", "export"})
FORMATS: frozenset[str] = frozenset({"csv", "xlsx", "pdf"})


@dataclass(frozen=True, slots=True)
class RunState:
    """One ``reporting.report_run`` row as the worker sees it."""

    id: UUID
    tenant_id: UUID
    kind: str
    format: str
    report_id: UUID | None
    query_name: str | None
    entity_key: str
    params: dict[str, Any]
    definition: dict[str, Any]
    requested_by: UUID | None
    roles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RenderedRun:
    """Rendered export bytes plus row count."""

    data: bytes
    filename: str
    total_rows: int


def _row_to_run(row: Any) -> RunState:
    import json as _json

    params = row["params"]
    definition = row["definition"]
    roles_value = row.get("roles", [])
    if isinstance(params, str):
        params = _json.loads(params)
    if isinstance(definition, str):
        definition = _json.loads(definition)
    if isinstance(roles_value, str):
        roles_value = _json.loads(roles_value)
    return RunState(
        id=UUID(str(row["id"])),
        tenant_id=UUID(str(row["tenant_id"])),
        kind=str(row["kind"]),
        format=str(row["format"]),
        report_id=UUID(str(row["report_id"])) if row["report_id"] is not None else None,
        query_name=row["query_name"],
        entity_key=str(row["entity_key"] or ""),
        params=dict(params or {}),
        definition=dict(definition or {}),
        requested_by=UUID(str(row["requested_by"])) if row["requested_by"] else None,
        roles=tuple(str(role) for role in (roles_value or [])),
    )


async def resolve_saved_report(engine: Any, report_id: UUID) -> dict[str, Any]:
    """Load one saved report row the caller may run (404 otherwise).

    The generic read enforces the read grant and document shares; the
    report's own ``allowed_roles`` narrows visibility further (empty
    means every role with a read grant). Row visibility is NOT decided
    here: the run funnels into the builder/query path with the caller's
    engine, so record rules apply at execution time.
    """
    from erp_api.resource.read import read_document

    saved = await read_document(engine, REPORT, report_id)
    _check_allowed_roles(engine, saved)
    return saved


def run_expired(row: dict[str, Any]) -> bool:
    """True when the run's 7-day result window has passed."""
    from datetime import UTC, datetime

    expires_at = row.get("expires_at")
    if expires_at is None:
        return False
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)
    now = datetime.now(UTC)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return now >= expires_at


def _check_allowed_roles(engine: Any, saved: dict[str, Any]) -> None:
    """Refuse reports whose ``allowed_roles`` exclude the caller (as 404).

    Query-kind rows never run for everyone: an empty list defaults to
    Tenant Admin only, because field permission levels do not apply to
    query reports and the roles list is the access gate.
    """
    import json as _json

    allowed = saved.get("allowed_roles") or []
    if isinstance(allowed, str):
        allowed = _json.loads(allowed)
    allowed = [str(role) for role in allowed]
    if not allowed and str(saved.get("kind", "")) == "query":
        allowed = ["Tenant Admin"]
    if allowed and set(engine.roles).isdisjoint(allowed):
        raise errors.NotFound(
            "Unknown report",
            code="not_found",
            params={"report": str(saved.get("id", ""))},
        )


def check_dashboard_visible(engine: Any, dashboard: dict[str, Any]) -> None:
    """Refuse dashboards whose ``allowed_roles`` exclude the caller."""
    _check_allowed_roles(engine, dashboard)


#: Widget kinds a dashboard may bind (bar/line/pie render via Recharts).
WIDGET_KINDS: frozenset[str] = frozenset({"number", "bar", "line", "pie"})

#: Most widgets on one dashboard (server-side bound, §18 performance).
DASHBOARD_MAX_WIDGETS = 24


def validate_dashboard_layout(layout: Any) -> list[dict[str, Any]]:
    """Validate a dashboard layout (widget ids unique, sources exclusive)."""
    if not isinstance(layout, dict):
        raise errors.ValidationError(
            "Dashboard layout must be an object",
            field_errors=[{"field": "layout", "message": "layout must be an object"}],
        )
    widgets = layout.get("widgets", [])
    if not isinstance(widgets, list) or len(widgets) > DASHBOARD_MAX_WIDGETS:
        raise errors.ValidationError(
            "Dashboard layout needs a 'widgets' list of at most"
            f" {DASHBOARD_MAX_WIDGETS}",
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
        if widget.get("kind") not in WIDGET_KINDS:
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
        if widget.get("definition") is not None and not isinstance(
            widget.get("entity_key"), str
        ):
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
                "params": widget.get("params")
                if isinstance(widget.get("params"), dict)
                else {},
                "label_column": widget.get("label_column", "label"),
                "value_column": widget.get("value_column", "value"),
                "x": widget.get("x", 0),
                "y": widget.get("y", 0),
                "w": widget.get("w", 6),
                "h": widget.get("h", 4),
            }
        )
    return cleaned


def _parse_report_id(raw: Any) -> UUID:
    """Parse a widget's ``report_id`` (malformed ids are 400, never 500)."""
    try:
        return UUID(str(raw))
    except (ValueError, AttributeError, TypeError) as exc:
        raise errors.ValidationError(
            f"Invalid report_id {raw!r}: must be a UUID",
            field_errors=[{"field": "layout", "message": "report_id must be a UUID"}],
        ) from exc


async def run_dashboard_widgets(
    engine: Any, dashboard: dict[str, Any]
) -> list[dict[str, Any]]:
    """Render every widget with the VIEWER's permissions (live runs).

    Each widget executes through the same run path as the report viewer,
    so a dashboard shared with someone shows only what that viewer may
    read; a widget whose source the viewer cannot read fails
    individually (``{"error": ...}``) without hiding the other widgets.
    Every widget runs inside its own savepoint: a database error in one
    widget rolls back only that widget, never its siblings.
    """
    import json as _json

    check_dashboard_visible(engine, dashboard)
    layout = dashboard.get("layout") or {}
    if isinstance(layout, str):
        layout = _json.loads(layout)
    rendered: list[dict[str, Any]] = []
    for widget in validate_dashboard_layout(layout):
        try:
            async with engine.tx.connection.transaction():
                if widget["report_id"] is not None:
                    payload = await run_now(
                        engine,
                        report_id=_parse_report_id(widget["report_id"]),
                        params=dict(widget["params"]),
                    )
                elif widget["query_name"] is not None:
                    payload = await run_now(
                        engine,
                        query_name=str(widget["query_name"]),
                        params=dict(widget["params"]),
                    )
                else:
                    payload = await run_now(
                        engine,
                        entity_key=str(widget["entity_key"]),
                        definition=dict(widget["definition"] or {}),
                        params=dict(widget["params"]),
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
        else:
            rendered.append(
                {
                    "id": widget["id"],
                    "title": widget["title"],
                    "kind": widget["kind"],
                    "result": payload,
                    "error": None,
                }
            )
    return rendered


async def create_run(
    engine: Any,
    *,
    kind: str,
    format: str,
    report_id: UUID | None = None,
    query_name: str | None = None,
    entity_key: str = "",
    params: dict[str, Any] | None = None,
    definition: dict[str, Any] | None = None,
) -> RunState:
    """Insert a ``pending`` run row and emit the worker wake-up (same tx)."""
    from erp_core.outbox import emit_event

    if kind not in KINDS:
        raise errors.ValidationError(
            f"Invalid kind {kind!r}: must be one of run, export",
            field_errors=[{"field": "kind", "message": "must be one of run, export"}],
        )
    if format not in FORMATS:
        raise errors.ValidationError(
            f"Invalid format {format!r}: must be one of csv, xlsx, pdf",
            field_errors=[{"field": "format", "message": "must be one of csv, xlsx, pdf"}],
        )
    if format == "pdf":
        # NOTE: PDF rendering is not wired in this slice: the printing
        # feature renders documents, not report tables. Reject at
        # enqueue (400) instead of queueing a job that must fail.
        raise errors.ValidationError(
            "PDF export is not available in this slice: export CSV or XLSX instead",
            field_errors=[{"field": "format", "message": "PDF export is not wired yet"}],
        )
    targets = [bool(report_id), bool(query_name), bool(definition and definition != {})]
    if sum(targets) != 1:
        raise errors.ValidationError(
            "A run names exactly one of report_id, query_name or definition",
            field_errors=[{"field": "report_id", "message": "exactly one target is required"}],
        )
    if definition is not None:
        _builder.validate_builder_definition(definition)
        if not entity_key:
            raise errors.ValidationError(
                "Ad-hoc runs need an 'entity_key'",
                field_errors=[{"field": "entity_key", "message": "entity_key is required"}],
            )
    if query_name is not None:
        entity_key = _queries.load_query_report(query_name).entity
    if report_id is not None:
        saved = await resolve_saved_report(engine, report_id)
        entity_key = str(saved.get("entity_key", ""))
    if not entity_key:
        raise errors.ValidationError(
            "Report runs need an 'entity_key'",
            field_errors=[{"field": "entity_key", "message": "entity_key is required"}],
        )
    import json as _json
    import uuid as _uuid

    row = await engine.tx.connection.fetchrow(
        "INSERT INTO reporting.report_run"
        " (tenant_id, name, kind, format, report_id, query_name, entity_key,"
        "  status, requested_by, roles, params, definition)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending', $8, $9::jsonb, $10::jsonb, $11::jsonb)"
        " RETURNING *",
        engine.tenant_id,
        f"RPTR-{_uuid.uuid4().hex[:8].upper()}",
        kind,
        format,
        report_id,
        query_name,
        entity_key,
        engine.user_id,
        _json.dumps(list(engine.roles)),
        _json.dumps(params or {}),
        _json.dumps(definition or {}),
    )
    if row is None:  # pragma: no cover - insert always returns
        raise errors.IntegrationError("Report run insert returned no row")
    await emit_event(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        event_type=EXPORT_EVENT_TYPE,
        payload={"run_id": str(row["id"])},
        entity_key=RUN,
        document_id=UUID(str(row["id"])),
    )
    state = _row_to_run(row)
    return RunState(
        id=state.id,
        tenant_id=state.tenant_id,
        kind=state.kind,
        format=state.format,
        report_id=state.report_id,
        query_name=state.query_name,
        entity_key=state.entity_key,
        params=state.params,
        definition=state.definition,
        requested_by=state.requested_by,
        roles=tuple(engine.roles),
    )


async def claim_run(connection: Any, *, run_id: UUID, tenant_id: UUID) -> RunState | None:
    """Claim a ``pending`` run row (``pending`` -> ``running``, atomic)."""
    row = await connection.fetchrow(
        "UPDATE reporting.report_run SET status = 'running', modified_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status = 'pending'"
        " RETURNING *",
        run_id,
        tenant_id,
    )
    if row is None:
        return None
    return _row_to_run(row)


async def finish_run(
    connection: Any,
    *,
    run_id: UUID,
    tenant_id: UUID,
    result_key: str,
    result_size: int,
    total_rows: int,
) -> None:
    """Mark a run ``done`` with its S3 key (visible to the status poll)."""
    await connection.execute(
        "UPDATE reporting.report_run"
        " SET status = 'done', result_key = $3, result_size = $4,"
        " total_rows = $5, finished_at = now(), modified_at = now()"
        " WHERE id = $1 AND tenant_id = $2",
        run_id,
        tenant_id,
        result_key,
        result_size,
        total_rows,
    )


async def fail_run(connection: Any, *, run_id: UUID, tenant_id: UUID, error: str) -> None:
    """Mark a run ``failed`` with the cause (the status poll surfaces it)."""
    await connection.execute(
        "UPDATE reporting.report_run"
        " SET status = 'failed', error = $3, finished_at = now(), modified_at = now()"
        " WHERE id = $1 AND tenant_id = $2",
        run_id,
        tenant_id,
        error[:2000],
    )


async def _payload_for(engine: Any, claimed: RunState) -> dict[str, Any]:
    """Execute the run's report with the requester's engine (rules apply)."""
    if claimed.query_name is not None:
        report = _queries.load_query_report(claimed.query_name)
        return await _queries.run_query_report(engine, report, claimed.params)
    if claimed.definition:
        if not claimed.entity_key:
            raise errors.ValidationError(
                "Ad-hoc runs need an entity_key",
                field_errors=[{"field": "entity_key", "message": "entity_key is required"}],
            )
        return await _builder.run_builder(engine, claimed.entity_key, claimed.definition)
    if claimed.report_id is not None:
        saved = await resolve_saved_report(engine, claimed.report_id)
        kind = str(saved.get("kind", "builder"))
        entity_key = str(saved.get("entity_key", ""))
        if kind == "query":
            report = _queries.load_query_report(str(saved.get("query_name", "")))
            return await _queries.run_query_report(engine, report, claimed.params)
        definition = saved.get("definition") or {}
        if isinstance(definition, str):
            import json as _json

            definition = _json.loads(definition)
        return await _builder.run_builder(engine, entity_key, dict(definition))
    raise errors.ValidationError(  # pragma: no cover - create_run guards this
        "Report run has no target",
        field_errors=[{"field": "report_id", "message": "report run has no target"}],
    )


async def execute_run_payload(
    engine: Any, claimed: RunState
) -> tuple[list[str], list[dict[str, Any]]]:
    """Run the payload and return ``(columns, rows)`` capped for export."""
    payload = await _payload_for(engine, claimed)
    columns = [str(column.get("name", "")) for column in payload.get("columns", [])]
    rows = list(payload.get("rows", []))
    if len(rows) > EXPORT_MAX_ROWS:
        rows = rows[:EXPORT_MAX_ROWS]
    return columns, rows


async def execute_run(engine: Any, claimed: RunState) -> RenderedRun:
    """Run the payload and render the run's file (CSV/XLSX; PDF gated)."""
    if claimed.format == "pdf":
        available = await engine.features.available("printing.render")
        if not available:
            raise RuntimeError(
                "PDF export needs the printing feature (printing.render):"
                " enable the printing module or export CSV/XLSX instead."
            )
        raise RuntimeError(
            "PDF report rendering is not wired in this slice: the printing"
            " feature renders documents, not report tables (see the"
            " authoring guide for the follow-up)."
        )
    columns, rows = await execute_run_payload(engine, claimed)
    rendered: ExportFile = (
        render_xlsx(columns, rows) if claimed.format == "xlsx" else render_csv(columns, rows)
    )
    return RenderedRun(data=rendered.data, filename=rendered.filename, total_rows=len(rows))


async def run_now(
    engine: Any,
    *,
    report_id: UUID | None = None,
    query_name: str | None = None,
    entity_key: str = "",
    params: dict[str, Any] | None = None,
    definition: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a small report inline (below the job threshold)."""
    claimed = RunState(
        id=UUID(int=0),
        tenant_id=engine.tenant_id,
        kind="run",
        format="csv",
        report_id=report_id,
        query_name=query_name,
        entity_key=entity_key,
        params=dict(params or {}),
        definition=dict(definition or {}),
        requested_by=engine.user_id,
        roles=tuple(engine.roles),
    )
    if query_name is not None:
        report = _queries.load_query_report(query_name)
        return await _queries.run_query_report(engine, report, params)
    if definition:
        if not entity_key:
            raise errors.ValidationError(
                "Ad-hoc runs need an entity_key",
                field_errors=[{"field": "entity_key", "message": "entity_key is required"}],
            )
        return await _builder.run_builder(engine, entity_key, definition)
    if report_id is not None:
        return await _payload_for(engine, claimed)
    raise errors.ValidationError(
        "A run names exactly one of report_id, query_name or definition",
        field_errors=[{"field": "report_id", "message": "exactly one target is required"}],
    )


async def notify_run_done(features_holder: Any, claimed: RunState, *, link: str) -> None:
    """Notify the requester through ``notifications.send`` (skip when absent)."""
    features = features_holder.features
    recipients = [str(claimed.requested_by)] if claimed.requested_by is not None else []
    if not recipients:
        return
    await features.call(
        "notifications.send",
        features_holder.connection,
        tenant_id=claimed.tenant_id,
        template="reporting_run_done",
        context={"run_id": str(claimed.id), "format": claimed.format, "link": link},
        recipients=recipients,
        channels=["in_app"],
        link_entity=RUN,
        link_id=claimed.id,
        fallback="skip",
    )
