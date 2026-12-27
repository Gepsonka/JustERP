"""Attacks on the reporting routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

import uuid
from typing import Any

from crm_attacks import customer
from erp_core.db import engine_transaction_for_job, get_pool
from erp_core.events import WorkerEvent
from erp_reporting.jobs import render_export
from erp_worker.runner import HandlerContext
from isolation_kit import Attack, Call, Company, NoIds, Prepared, SharedNames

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


async def _finished_run(c: Company) -> str:
    """An export whose file is written."""
    queued = await c.ok(
        "POST",
        f"{API}/runs",
        json={"kind": "export", "format": "csv", "report_id": await c.once(report)},
    )
    event = WorkerEvent(
        event_id=uuid.uuid4(),
        tenant_id=c.tenant_id,
        event_type="reporting.export",
        entity_key="reporting.ReportRun",
        document_id=uuid.UUID(queued["run_id"]),
        payload={"run_id": queued["run_id"]},
    )
    async with engine_transaction_for_job(tenant_id=c.tenant_id, pool=await get_pool()) as tx:
        ctx = HandlerContext(
            tenant_id=c.tenant_id, event_id=event.event_id, connection=tx.connection
        )
        await render_export(event, ctx)
    return str(queued["run_id"])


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
    ),
    Attack(f"POST {API}/run/report/{{report_id}}", _run_report),
    Attack(f"POST {API}/runs", _create_run),
    Attack(f"GET {API}/runs/{{run_id}}", _get_run),
    Attack(f"GET {API}/runs/{{run_id}}/download", _get_run),
    Attack(
        f"POST {API}/run/builder",
        _builder,
        account={ENTITY: frozenset({"read", "report"})},
        done=lambda body: len(body["rows"]) == 1,
    ),
    Attack(f"POST {API}/reports/validate", _validate),
    NoIds(f"GET {API}/reports/query", "the reports modules ship", _query_reports),
    SharedNames(
        f"POST {API}/run/query/{{key:path}}", "the report's name is a module's", _query_report
    ),
]
