"""Attacks on the reporting routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

import uuid
from typing import Any

from crm_attacks import customer
from erp_core.db import engine_transaction_for_job, get_pool
from erp_core.events import WorkerEvent
from erp_reporting.jobs import render_export
from erp_worker.runner import HandlerContext
from isolation_kit import Attack, Call, Company, Ids, Job, NoIds, Prepared, SharedNames

API = "/api/v1/reporting"
ENTITY = "crm.Customer"
_DEFINITION = {"fields": ["customer_name"]}


async def report(c: Company) -> str:
    """A saved report of the company's customers."""
    await c.once(customer)
    made = await c.create(
        "reporting.Report",
        {
            "title": c.unique("report-"),
            "kind": "builder",
            "entity_key": ENTITY,
            "definition": _DEFINITION,
        },
    )
    return str(made["id"])


async def dashboard(c: Company) -> str:
    made = await c.create(
        "reporting.Dashboard",
        {
            "title": c.unique("board-"),
            "layout": {
                "widgets": [{"id": "w", "kind": "number", "report_id": await c.once(report)}]
            },
        },
    )
    return str(made["id"])


async def _queued_run(c: Company, **body: Any) -> str:
    """An export nobody has worked on yet."""
    asked = body or {"report_id": await c.once(report)}
    queued = await c.ok("POST", f"{API}/runs", json={"kind": "export", "format": "csv", **asked})
    return str(queued["run_id"])


async def _work(c: Company, run_id: str) -> None:
    """What the worker does with a queued export."""
    event = WorkerEvent(
        event_id=uuid.uuid4(),
        tenant_id=c.tenant_id,
        event_type="reporting.export",
        entity_key="reporting.ReportRun",
        document_id=uuid.UUID(run_id),
        payload={"run_id": run_id},
    )
    async with engine_transaction_for_job(tenant_id=c.tenant_id, pool=await get_pool()) as tx:
        ctx = HandlerContext(
            tenant_id=c.tenant_id, event_id=event.event_id, connection=tx.connection
        )
        await render_export(event, ctx)


async def _finished_run(c: Company) -> str:
    """An export whose file is written."""
    run_id = await _queued_run(c)
    await _work(c, run_id)
    return run_id


async def _get_dashboard(c: Company) -> Prepared:
    return Prepared(
        ids={"dashboard": await c.once(dashboard)},
        call=lambda i: Call(path={"dashboard_id": i["dashboard"]}),
    )


async def _run_report(c: Company) -> Prepared:
    return Prepared(
        ids={"report": await c.once(report)},
        call=lambda i: Call(path={"report_id": i["report"]}, json={}),
    )


async def _create_run(c: Company) -> Prepared:
    return Prepared(
        ids={"report": await c.once(report)},
        call=lambda i: Call(json={"kind": "export", "format": "csv", "report_id": i["report"]}),
    )


async def _get_run(c: Company) -> Prepared:
    return Prepared(
        ids={"run": await c.once(_finished_run)},
        call=lambda i: Call(path={"run_id": i["run"]}),
    )


async def _unfinished_run(c: Company) -> Prepared:
    return Prepared(
        ids={"run": await c.once(_queued_run)},
        call=lambda i: Call(path={"run_id": i["run"]}),
    )


async def _run_of_a_filter(c: Company) -> Prepared:
    record = await c.once(customer)
    return Prepared(
        ids={"customer": record["id"]},
        call=lambda i: Call(
            json={"kind": "export", "entity_key": ENTITY, "definition": _only(i["customer"])}
        ),
    )


async def _file_of_a_filter(c: Company) -> Prepared:
    """The record's id is in the queued run, not in the request for its file."""
    record = await c.once(customer)

    async def call(i: Ids) -> Call:
        run_id = await _queued_run(c, entity_key=ENTITY, definition=_only(i["customer"]))
        await _work(c, run_id)
        return Call(path={"run_id": run_id}, planted=i["customer"])

    return Prepared(ids={"customer": record["id"]}, call=call)


async def _widget_of_a_report(c: Company) -> Prepared:
    """The report's id is in the dashboard, not in the request that runs it."""
    mine = await c.once(report)

    async def call(i: Ids) -> Call:
        board = await c.create(
            "reporting.Dashboard",
            {
                "title": c.unique("board-"),
                "layout": {"widgets": [{"id": "w", "kind": "number", "report_id": i["report"]}]},
            },
        )
        return Call(path={"dashboard_id": board["id"]}, planted=i["report"])

    return Prepared(ids={"report": mine}, call=call)


def _only(document: str) -> dict[str, Any]:
    return {**_DEFINITION, "filters": {"field": "id", "op": "in", "value": [document]}}


async def _builder(c: Company) -> Prepared:
    record = await c.once(customer)
    return Prepared(
        ids={"customer": record["id"]},
        call=lambda i: Call(json={"entity": ENTITY, "definition": _only(i["customer"])}),
    )


async def _validate(c: Company) -> Prepared:
    record = await c.once(customer)
    return Prepared(
        ids={"customer": record["id"]},
        call=lambda i: Call(
            json={"kind": "builder", "entity_key": ENTITY, "definition": _only(i["customer"])}
        ),
    )


async def _query_reports(c: Company) -> Prepared:
    return Prepared(call=lambda _i: Call())


async def _query_report(c: Company) -> Prepared:
    await c.once(_finished_run)  # the shipped report lists the company's runs
    return Prepared(call=lambda _i: Call(path={"key": "reporting.runs_by_status"}, json={}))


ROUTES = [
    Attack(f"GET {API}/dashboards/{{dashboard_id}}", _get_dashboard),
    Attack(
        f"POST {API}/dashboards/{{dashboard_id}}/run",
        _get_dashboard,
        done=lambda body: all(widget["error"] is None for widget in body["widgets"]),
        holds=(),
    ),
    # A widget names a report by id, kept as it was typed; running looks it up
    # in the caller's company and answers "Unknown report".
    Attack(
        f"POST {API}/dashboards/{{dashboard_id}}/run",
        _widget_of_a_report,
        keeps="reporting.dashboard",
        done=lambda body: all(widget["error"] is None for widget in body["widgets"]),
    ),
    Attack(f"POST {API}/run/report/{{report_id}}", _run_report, holds=()),
    Attack(f"POST {API}/runs", _create_run, holds=("json.report_id",)),
    # A run keeps the filter it was asked for; the worker reads as the caller.
    Attack(
        f"POST {API}/runs",
        _run_of_a_filter,
        holds=("json.definition.filters.value[]",),
        keeps="reporting.run_content",
    ),
    Attack(f"GET {API}/runs/{{run_id}}", _get_run),
    Attack(
        f"GET {API}/runs/{{run_id}}",
        _unfinished_run,
        done=lambda body: body["status"] == "pending",
    ),
    Attack(f"GET {API}/runs/{{run_id}}/download", _get_run),
    Attack(f"GET {API}/runs/{{run_id}}/download", _file_of_a_filter, keeps="reporting.run_content"),
    Attack(f"GET {API}/runs/{{run_id}}/download", _unfinished_run, status=frozenset({404})),
    Attack(
        f"POST {API}/run/builder",
        _builder,
        account={ENTITY: frozenset({"read", "report"})},
        done=lambda body: len(body["rows"]) == 1,
        holds=("json.definition.filters.value[]",),
    ),
    Attack(f"POST {API}/reports/validate", _validate, holds=("json.definition.filters.value[]",)),
    NoIds(f"GET {API}/reports/query", "the reports modules ship", _query_reports),
    SharedNames(
        f"POST {API}/run/query/{{key:path}}",
        "the report's name is a module's, and none takes parameters",
        _query_report,
        holds=(),
    ),
]
JOBS = [Job(render_export, _queued_run, "run_id")]
