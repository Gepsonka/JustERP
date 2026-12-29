"""Saved-report and run orchestration (issue #53, ARCHITECTURE.md §18).

The API creates a ``reporting.report_run`` row plus the outbox wake-up
event in the same transaction; the worker (``jobs.py``) claims the row,
re-runs the report as the REQUESTER with the roles of the moment, renders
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

import json
import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from erp_core import errors
from erp_core.sdk import (
    NOW,
    In,
    Lt,
    Ne,
    Table,
    delete_where,
    insert,
    update,
    update_where,
    upsert,
)
from erp_core.sdk.files import MY_FILES_PAGE, wait_for_files
from erp_core.time_zones import current_zone

from erp_reporting import access as _access
from erp_reporting import builder as _builder
from erp_reporting import query_reports as _queries
from erp_reporting.exports import (
    EXPORT_EVENT_TYPE,
    ExportFile,
    decimal_text,
    render_csv,
    render_xlsx,
)
from erp_reporting.failures import FAILED
from erp_reporting.groups import cut_off_text, report_text
from erp_reporting.sources import (
    ReportSource,
    check_allowed_roles,
    open_saved_report,
    resolve_source,
)

__all__ = [
    "RenderedRun",
    "RunState",
    "claim_run",
    "create_run",
    "execute_run_payload",
    "expired_with_file",
    "fail_run",
    "finish_run",
    "forget_files",
    "forget_runs",
    "mark_files_gone",
    "notify_run_done",
    "run_now",
]

logger = logging.getLogger(__name__)

DASHBOARD = "reporting.Dashboard"
RUN = "reporting.ReportRun"

KINDS: frozenset[str] = frozenset({"run", "export"})
FORMATS: frozenset[str] = frozenset({"csv", "xlsx", "pdf"})

#: Naming series for run rows (the one of the entity ``ReportRun``).
RUN_NAMING_SERIES = "RPTR-.#####"

#: How long a run and its file can be downloaded.
RUN_RETENTION = timedelta(days=7)

#: After this a waiting run is given up. The attempts take minutes; the rest
#: is for a queue that is behind or a worker that was down.
WAIT_MINUTES = 30

RUN_TABLE = Table(
    "reporting.report_run",
    columns=(
        "name",
        "kind",
        "format",
        "report_id",
        "query_name",
        "entity_key",
        "status",
        "requested_by",
        "language",
        "result_key",
        "result_size",
        "total_rows",
        "found_rows",
        "expires_at",
        "finished_at",
        "file_gone_at",
        "owner_id",
        "modified_at",
        "version",
    ),
)

#: What a run was asked for and what its file shows. Not on the run: the change
#: history of an entity keeps every value for ever, this one is deleted.
RUN_CONTENT = Table(
    "reporting.run_content",
    columns=("run_id", "params", "definition", "shown", "failure"),
    key=("run_id",),
)


@dataclass(frozen=True, slots=True)
class RunState:
    """One report run as the worker sees it."""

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
    #: What the file is written in.
    language: str


@dataclass(frozen=True, slots=True)
class RenderedRun:
    """Rendered export bytes, and how much of the report is in them."""

    data: bytes
    filename: str
    total_rows: int
    #: More than ``total_rows`` when the report was cut off.
    found_rows: int


def _row_to_run(row: Any, *, params: dict[str, Any], definition: dict[str, Any]) -> RunState:
    return RunState(
        id=UUID(str(row["id"])),
        tenant_id=UUID(str(row["tenant_id"])),
        kind=str(row["kind"]),
        format=str(row["format"]),
        report_id=UUID(str(row["report_id"])) if row["report_id"] is not None else None,
        query_name=row["query_name"],
        entity_key=str(row["entity_key"] or ""),
        params=params,
        definition=definition,
        requested_by=UUID(str(row["requested_by"])) if row["requested_by"] else None,
        language=str(row["language"]),
    )


def run_expired(row: dict[str, Any]) -> bool:
    """True when the run's 7-day result window has passed."""
    expires_at = row.get("expires_at")
    if expires_at is None:
        return False
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)
    now = datetime.now(UTC)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return now >= expires_at


def check_dashboard_visible(engine: Any, dashboard: dict[str, Any]) -> None:
    """Refuse dashboards whose ``allowed_roles`` exclude the caller."""
    check_allowed_roles(engine, dashboard)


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
            f"Dashboard layout needs a 'widgets' list of at most {DASHBOARD_MAX_WIDGETS}",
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


def _parse_report_id(raw: Any) -> UUID:
    """Parse a widget's ``report_id`` (malformed ids are 400, never 500)."""
    try:
        return UUID(str(raw))
    except (ValueError, AttributeError, TypeError) as exc:
        raise errors.ValidationError(
            f"Invalid report_id {raw!r}: must be a UUID",
            field_errors=[{"field": "layout", "message": "report_id must be a UUID"}],
        ) from exc


def _report_key(raw: Any) -> str:
    """One report in any spelling; what is no id stays as it was written."""
    try:
        return str(UUID(str(raw)))
    except ValueError:
        return str(raw)


def _widget_reports(layout: Any) -> set[str]:
    """The saved reports that the widgets of a layout name."""
    if isinstance(layout, str):
        layout = json.loads(layout)
    widgets = layout.get("widgets") if isinstance(layout, dict) else None
    if not isinstance(widgets, list):
        return set()  # A run says what is wrong with the layout.
    return {
        _report_key(widget["report_id"])
        for widget in widgets
        if isinstance(widget, dict) and widget.get("report_id")
    }


async def check_widget_reports(doc: Any, ctx: Any) -> None:
    """``validate`` hook: a widget names a report that its author may open.

    Judged like a link of a form: only what the save changes, so a dashboard with
    a report that was deleted or closed since, or with an id that is none, can
    still be edited and repaired.
    """
    named = _widget_reports(doc.get("layout"))
    if named and ctx.document_id is not None:
        stored = await ctx.get(DASHBOARD, ctx.document_id)
        named -= _widget_reports(stored.get("layout"))
    for report_id in sorted(_parse_report_id(raw) for raw in named):
        try:
            await open_saved_report(ctx.engine, report_id)
        except (errors.NotFound, errors.PermissionDenied) as exc:
            message = f"a widget names the report {report_id}, which you cannot open"
            raise errors.ValidationError(
                f"Invalid {DASHBOARD} document: {message}",
                field_errors=[{"field": "layout", "message": message}],
            ) from exc


async def run_dashboard_widgets(
    engine: Any, dashboard: dict[str, Any], *, language: str = "en"
) -> list[dict[str, Any]]:
    """Render every widget with the VIEWER's permissions (live runs).

    Each widget executes through the same run path as the report viewer,
    so a dashboard shared with someone shows only what that viewer may
    read; a widget whose source the viewer cannot read fails
    individually (``{"error": ...}``) without hiding the other widgets.
    Every widget runs inside its own savepoint: a database error in one
    widget rolls back only that widget, never its siblings.
    """
    check_dashboard_visible(engine, dashboard)
    layout = dashboard.get("layout") or {}
    if isinstance(layout, str):
        layout = json.loads(layout)
    rendered: list[dict[str, Any]] = []
    for widget in validate_dashboard_layout(layout):
        try:
            async with engine.tx.connection.transaction():
                if widget["report_id"] is not None:
                    payload = await run_now(
                        engine,
                        report_id=_parse_report_id(widget["report_id"]),
                        params=dict(widget["params"]),
                        language=language,
                    )
                elif widget["query_name"] is not None:
                    payload = await run_now(
                        engine,
                        query_name=str(widget["query_name"]),
                        params=dict(widget["params"]),
                        language=language,
                    )
                else:
                    payload = await run_now(
                        engine,
                        entity_key=str(widget["entity_key"]),
                        definition=dict(widget["definition"] or {}),
                        params=dict(widget["params"]),
                        language=language,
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
    language: str = "en",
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
    source = await resolve_source(
        engine,
        report_id=report_id,
        query_name=query_name,
        entity_key=entity_key,
        definition=definition,
    )
    await _access.require_export(engine, source)
    from erp_core.naming import allocate_name

    row = await insert(
        engine.tx.connection,
        RUN_TABLE,
        {
            "name": await allocate_name(tenant_id=engine.tenant_id, series=RUN_NAMING_SERIES),
            "kind": kind,
            "format": format,
            "report_id": report_id,
            "query_name": query_name,
            "entity_key": source.entity_key,
            "status": "pending",
            "requested_by": engine.user_id,
            # The record API shows a run to its owner.
            "owner_id": engine.user_id,
            "language": language,
            "expires_at": datetime.now(UTC) + RUN_RETENTION,
        },
        tenant_id=engine.tenant_id,
    )
    await insert(
        engine.tx.connection,
        RUN_CONTENT,
        {
            "run_id": row["id"],
            "params": json.dumps(params or {}),
            "definition": json.dumps(definition or {}),
        },
        tenant_id=engine.tenant_id,
    )
    await emit_event(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        event_type=EXPORT_EVENT_TYPE,
        payload={"run_id": str(row["id"]), "time_zone": current_zone().key},
        records=(),
        entity_key=RUN,
        document_id=UUID(str(row["id"])),
    )
    return _row_to_run(row, params=params or {}, definition=definition or {})


async def claim_run(connection: Any, *, run_id: UUID, tenant_id: UUID) -> RunState | None:
    """Claim a ``pending`` run row (``pending`` -> ``running``, atomic)."""
    row = await update(
        connection,
        RUN_TABLE,
        run_id,
        {"status": "running", "modified_at": NOW},
        where={"status": "pending"},
        tenant_id=tenant_id,
    )
    if row is None:
        return None
    content = await connection.fetchrow(
        "SELECT params, definition FROM reporting.run_content WHERE tenant_id = $1 AND run_id = $2",
        tenant_id,
        run_id,
    )
    return _row_to_run(
        row,
        params=json.loads(content["params"]) if content else {},
        definition=json.loads(content["definition"]) if content else {},
    )


async def finish_run(
    connection: Any,
    *,
    run_id: UUID,
    tenant_id: UUID,
    result_key: str,
    result_size: int,
    total_rows: int,
    found_rows: int,
    shown: dict[str, Any],
) -> None:
    """Mark a run ``done`` with its S3 key (visible to the status poll).

    ``shown`` is what the file shows (:func:`erp_reporting.access.shown_by`),
    compared with the caller's rights when it is fetched.
    """
    await _add_content(connection, run_id, {"shown": json.dumps(shown)}, tenant_id=tenant_id)
    await update(
        connection,
        RUN_TABLE,
        run_id,
        {
            "status": "done",
            "result_key": result_key,
            "result_size": result_size,
            "total_rows": total_rows,
            "found_rows": found_rows,
            "finished_at": NOW,
            "modified_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def fail_run(
    connection: Any, *, run_id: UUID, tenant_id: UUID, failure: dict[str, Any]
) -> None:
    """Mark a run ``failed`` with the cause (:func:`erp_reporting.failures.failure_of`)."""
    content = {"failure": json.dumps(failure)}
    await _add_content(connection, run_id, content, tenant_id=tenant_id)
    await update(
        connection,
        RUN_TABLE,
        run_id,
        {"status": "failed", "finished_at": NOW, "modified_at": NOW},
        tenant_id=tenant_id,
    )


async def end_overdue(connection: Any, *, tenant_id: UUID) -> int:
    """Fail the runs that waited longer than :data:`WAIT_MINUTES`; return how many.

    An attempt that is cut off, by a timeout or because the worker died, is
    rolled back and cannot write down that it failed. The run a worker is busy
    with is left alone.
    """
    rows = await connection.fetch(
        "SELECT id FROM reporting.report_run"
        " WHERE tenant_id = $1 AND status IN ('pending', 'running')"
        " AND created_at <= now() - make_interval(mins => $2) FOR UPDATE SKIP LOCKED",
        tenant_id,
        WAIT_MINUTES,
    )
    for row in rows:
        await fail_run(connection, run_id=row["id"], tenant_id=tenant_id, failure={"code": FAILED})
    return len(rows)


async def _add_content(
    connection: Any, run_id: UUID, values: dict[str, Any], *, tenant_id: UUID
) -> None:
    await upsert(
        connection,
        RUN_CONTENT,
        {"run_id": run_id, **values},
        conflict=["run_id"],
        update=list(values),
        tenant_id=tenant_id,
    )


async def forget_runs(connection: Any, *, tenant_id: UUID, overdue_only: bool) -> int:
    """Expire the tenant's runs and empty them; return how many.

    The row stays: who ran what, when, and how many rows it had. Its file is
    deleted by the clean-up (:func:`expired_with_file`). ``overdue_only``
    leaves the runs whose time isn't over.
    """
    where: dict[str, Any] = {"status": Ne("expired")}
    if overdue_only:
        where["expires_at"] = Lt(NOW)
    forgotten = await update_where(
        connection,
        RUN_TABLE,
        {
            "status": "expired",
            "expires_at": NOW,
            "modified_at": NOW,
        },
        where,
        tenant_id=tenant_id,
    )
    if forgotten:
        await delete_where(
            connection,
            RUN_CONTENT,
            {"run_id": In([row["id"] for row in forgotten])},
            tenant_id=tenant_id,
        )
    return len(forgotten)


async def forget_files(connection: Any, *, tenant_id: UUID) -> None:
    """Take back every report file of the tenant, whoever's it is.

    For anonymization (the ``reporting.forget_files`` feature): a report can
    show the person without naming them in its definition, so all of them go,
    the ones that wait included. Nobody can fetch one from then on; the
    clean-up deletes them from the storage once the caller's transaction is
    through, because a deleted file doesn't come back when that fails. Files
    under way are finished first, and new ones wait, so call this before
    changing any record.
    """
    await wait_for_files(connection, tenant_id=tenant_id, module="reporting")
    await forget_runs(connection, tenant_id=tenant_id, overdue_only=False)


async def expired_with_file(connection: Any, *, tenant_id: UUID) -> list[tuple[UUID, str]]:
    """``(id, format)`` of expired runs whose file may still be stored, a few hundred.

    The longest expired first; :func:`put_off_files` moves a run to the end.
    """
    rows = await connection.fetch(
        "SELECT id, format FROM reporting.report_run"
        " WHERE tenant_id = $1 AND status = 'expired' AND file_gone_at IS NULL"
        " ORDER BY modified_at, id LIMIT 300",
        tenant_id,
    )
    return [(UUID(str(row["id"])), str(row["format"])) for row in rows]


async def put_off_files(connection: Any, run_ids: Collection[UUID], *, tenant_id: UUID) -> None:
    """Try these files again after the others, or they would stand in their way."""
    if run_ids:
        await update_where(
            connection,
            RUN_TABLE,
            {"modified_at": NOW},
            {"id": In(list(run_ids))},
            tenant_id=tenant_id,
        )


async def mark_files_gone(connection: Any, run_ids: Collection[UUID], *, tenant_id: UUID) -> None:
    """Write down that the storage holds nothing of these runs any more."""
    if run_ids:
        await update_where(
            connection,
            RUN_TABLE,
            {"file_gone_at": NOW, "result_key": None},
            {"id": In(list(run_ids))},
            tenant_id=tenant_id,
        )


async def _payload_for(
    engine: Any,
    source: ReportSource,
    params: dict[str, Any] | None,
    *,
    language: str,
    bounds: _builder.Bounds = _builder.SCREEN,
) -> dict[str, Any]:
    """Execute a report with the caller's engine (rules apply)."""
    if source.query is not None:
        return await _queries.run_query_report(engine, source.query, params)
    return await _builder.run_builder(
        engine, source.entity_key, source.definition, language=language, bounds=bounds
    )


async def source_of(engine: Any, claimed: RunState) -> ReportSource:
    """What a claimed run executes, as its requester finds it now."""
    if not (claimed.report_id or claimed.query_name or claimed.definition):
        # The run lost it with the saved report.
        raise errors.NotFound(f"The report of run {claimed.id} was deleted")
    return await resolve_source(
        engine,
        report_id=claimed.report_id,
        query_name=claimed.query_name,
        entity_key=claimed.entity_key,
        definition=claimed.definition,
    )


async def execute_run_payload(
    engine: Any, claimed: RunState, source: ReportSource
) -> tuple[list[str], list[dict[str, Any]], int]:
    """``(columns, rows, found)`` for the file; ``found`` counts the rows cut off too."""
    payload = await _payload_for(
        engine, source, claimed.params, language=claimed.language, bounds=_builder.FILE
    )
    if not payload.get("columns") or "rows" not in payload:  # Never an empty file.
        raise errors.ValidationError(
            report_text("reporting.runs.no_table", "en"), code="reporting.runs.no_table"
        )
    columns = [str(column["name"]) for column in payload["columns"]]
    rows = list(payload["rows"])
    # The records left out of a grouped report are in its line "Other".
    cut_off = payload.get("truncated") and "groups" not in payload
    return columns, rows, int(payload["total_rows"]) if cut_off else len(rows)


async def execute_run(engine: Any, claimed: RunState, source: ReportSource) -> RenderedRun:
    """Run ``source`` and render the run's file (CSV/XLSX; PDF gated).

    The caller found the source (:func:`source_of`) and checked the rights on
    it. It isn't looked up again: the saved report may have been edited since.
    """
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
    columns, rows, found = await execute_run_payload(engine, claimed, source)
    rendered: ExportFile = (
        render_xlsx(columns, rows) if claimed.format == "xlsx" else render_csv(columns, rows)
    )
    return RenderedRun(
        data=rendered.data, filename=rendered.filename, total_rows=len(rows), found_rows=found
    )


async def run_now(
    engine: Any,
    *,
    report_id: UUID | None = None,
    query_name: str | None = None,
    entity_key: str = "",
    params: dict[str, Any] | None = None,
    definition: dict[str, Any] | None = None,
    language: str = "en",
) -> dict[str, Any]:
    """Execute a small report inline (below the job threshold).

    ``can_export`` tells the viewer whether the same report may be had as a file.
    """
    source = await resolve_source(
        engine,
        report_id=report_id,
        query_name=query_name,
        entity_key=entity_key,
        definition=definition,
    )
    payload = await _payload_for(engine, source, params, language=language)
    answer = {**payload, "can_export": await _access.may_export(engine, source)}
    return cast("dict[str, Any]", _json_ready(answer))


def _json_ready(value: Any) -> Any:
    """Amounts as text, like everywhere in the API: a JSON number would lose digits."""
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    return [_json_ready(item) for item in value] if isinstance(value, list) else value


async def notify_run_done(features_holder: Any, claimed: RunState, rendered: RenderedRun) -> None:
    """Notify the requester through ``notifications.send`` (skip when absent).

    The message links to "My files", not to the file: the download checks the
    rights of whoever fetches it. A refused message is logged: the report is finished and stays so.
    """
    features = features_holder.features
    recipients = [str(claimed.requested_by)] if claimed.requested_by is not None else []
    if not recipients:
        return
    language = claimed.language
    message = report_text("reporting.runs.notice.message", language, format=claimed.format.upper())
    if rendered.found_rows > rendered.total_rows:
        cut = cut_off_text(rendered.total_rows, rendered.found_rows, language)
        message = f"{message} {cut}"
    try:
        await features.call(
            "notifications.send",
            features_holder.connection,
            tenant_id=claimed.tenant_id,
            template="file_ready",
            context={
                "title": report_text("reporting.runs.notice.title", language),
                "message": message,
                "run_id": str(claimed.id),
            },
            recipients=recipients,
            channels=["in_app"],
            link_page=MY_FILES_PAGE,
            records=(),
            fallback="skip",
        )
    except errors.DomainError as exc:
        logger.warning("could not announce report run %s: %s", claimed.id, exc)
