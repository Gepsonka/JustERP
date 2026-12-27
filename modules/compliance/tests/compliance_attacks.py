"""Attacks on the compliance routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

import json
from typing import Any

from crm_attacks import customer
from isolation_kit import Attack, Call, Company, Ids, NoIds, Prepared

API = "/api/v1/compliance"
ENTITY = "crm.Customer"


async def _export_job(c: Company) -> str:
    """A queued export of everything about one of the company's customers."""
    record = await customer(c)
    job = await c.ok(
        "POST",
        f"{API}/exports",
        json={"kind": "subject", "entity": ENTITY, "document_id": record["id"]},
    )
    return str(job["id"])


def _job_call(i: Any) -> Call:
    return Call(path={"job_id": i["job"]})


async def _queued_export(c: Company) -> Prepared:
    return Prepared(ids={"job": await _export_job(c)}, call=_job_call)


async def _finished_export(c: Company) -> Prepared:
    job = await _export_job(c)
    await c.ok("POST", f"{API}/exports/{job}/run")
    return Prepared(ids={"job": job}, call=_job_call)


async def _full_export(c: Company) -> Prepared:
    """The whole company as one file, to be fetched and opened."""
    await customer(c)
    job = await c.ok("POST", f"{API}/exports", json={"kind": "full"})
    await c.ok("POST", f"{API}/exports/{job['id']}/run")
    return Prepared(ids={"job": job["id"]}, call=_job_call)


async def _run_for_a_record(c: Company) -> Prepared:
    """The record's id is in the job, not in the request that runs it."""
    record = await customer(c)

    async def call(i: Ids) -> Call:
        job = await c.ok(
            "POST",
            f"{API}/exports",
            json={"kind": "subject", "entity": ENTITY, "document_id": i["document"]},
        )
        return Call(path={"job_id": job["id"]}, planted=i["document"])

    return Prepared(ids={"document": record["id"]}, call=call)


async def _new_export(c: Company) -> Prepared:
    record = await customer(c)
    return Prepared(
        ids={"document": record["id"]},
        call=lambda i: Call(
            json={"kind": "subject", "entity": ENTITY, "document_id": i["document"]}
        ),
    )


def _preview(kind: str) -> Any:
    async def prepare(c: Company) -> Prepared:
        record = await customer(c)
        return Prepared(
            ids={"document": record["id"]},
            call=lambda i: Call(
                json={"kind": kind, "entity": ENTITY, "document_id": i["document"]}
            ),
        )

    return prepare


async def _preview_filtered(c: Company) -> Prepared:
    record = await customer(c)
    return Prepared(
        ids={"document": record["id"]},
        call=lambda i: Call(
            json={
                "kind": "entity",
                "entity": ENTITY,
                "filters": json.dumps({"field": "id", "op": "in", "value": [i["document"]]}),
            }
        ),
    )


async def _previewed(c: Company) -> tuple[dict[str, Any], dict[str, Any]]:
    """A confirmed-ready anonymization of a customer of its own, and its scope."""
    record = await customer(c)
    scope = {"kind": "document", "entity": ENTITY, "document_id": record["id"]}
    run = await c.ok("POST", f"{API}/anonymizations/preview", json=scope)
    return run, scope


async def _execute(c: Company) -> Prepared:
    run, scope = await _previewed(c)
    return Prepared(
        ids={"run": run["id"], "document": scope["document_id"]},
        call=lambda i: Call(
            json={
                "run_id": i["run"],
                "confirmation": run["confirmation"],
                "scope": {**scope, "document_id": i["document"]},
            }
        ),
    )


async def _a_run(c: Company) -> Prepared:
    run, _scope = await _previewed(c)
    return Prepared(ids={"run": run["id"]}, call=lambda i: Call(path={"run_id": i["run"]}))


async def _lists(c: Company) -> Prepared:
    """An export, and an anonymization that is done, so the log has a line."""
    run, scope = await _previewed(c)
    await c.ok(
        "POST",
        f"{API}/anonymizations/execute",
        json={"run_id": run["id"], "confirmation": run["confirmation"], "scope": scope},
    )
    await _export_job(c)
    return Prepared(call=lambda _i: Call())


ROUTES = [
    # A job may name any id: running it reads the record as the caller does,
    # which is attacked below.
    Attack(f"POST {API}/exports", _new_export, keeps="compliance.export_job"),
    Attack(f"GET {API}/exports/{{job_id}}", _queued_export),
    Attack(f"DELETE {API}/exports/{{job_id}}", _finished_export),
    Attack(f"POST {API}/exports/{{job_id}}/cancel", _queued_export),
    Attack(f"POST {API}/exports/{{job_id}}/run", _queued_export),
    Attack(f"POST {API}/exports/{{job_id}}/run", _run_for_a_record),
    Attack(f"GET {API}/exports/{{job_id}}/download", _finished_export),
    # Every file in the ZIP is read: nothing of another company may be in one.
    Attack(f"GET {API}/exports/{{job_id}}/download", _full_export),
    Attack(f"POST {API}/anonymizations/preview", _preview("document")),
    Attack(f"POST {API}/anonymizations/preview", _preview("subject")),
    Attack(f"POST {API}/anonymizations/preview", _preview_filtered),
    Attack(f"POST {API}/anonymizations/execute", _execute),
    Attack(f"GET {API}/anonymizations/{{run_id}}", _a_run),
    Attack(f"POST {API}/anonymizations/{{run_id}}/cancel", _a_run),
    NoIds(f"GET {API}/exports", "the caller's export jobs", _lists),
    NoIds(f"GET {API}/anonymizations", "the caller's runs", _lists),
    NoIds(f"GET {API}/anonymizations/log/entries", "the company's log", _lists),
]
