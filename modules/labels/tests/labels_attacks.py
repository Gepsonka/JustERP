"""Attacks on the label routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

import json
from typing import Any

from erp_labels.jobs import print_labels
from inventory_attacks import STOCK_ENTRY, receipt_entry
from isolation_kit import Attack, Call, Company, Job, NoIds, Prepared
from labels_helpers import run_job

API = "/api/v1/m/labels"
_DEFINITION = {
    "rows": "lines",
    "elements": [
        {"id": "n", "type": "field", "value": "doc.parent.name", "width": 30, "height": 5}
    ],
}


def _template_body(c: Company) -> dict[str, Any]:
    return {"title": c.unique("label-"), "entity": STOCK_ENTRY, "definition": _DEFINITION}


async def template(c: Company) -> dict[str, Any]:
    """A template of the company's own: one label per line of a stock entry."""
    return await c.ok("POST", f"{API}/templates", json=_template_body(c))  # type: ignore[no-any-return]


async def _label_stock(c: Company) -> str:
    listed = await c.ok("GET", "/api/v1/resource/labels.LabelStock", params={"limit": 100})
    return str(listed["items"][0]["id"])


async def _what(c: Company) -> dict[str, str]:
    """A template, a paper and a posted entry with its line."""
    made = await c.once(template)
    entry = await c.act(STOCK_ENTRY, await receipt_entry(c), "submit")
    return {
        "template": made["key"],
        "stock": await c.once(_label_stock),
        "document": entry["id"],
        "row": entry["lines"][0]["id"],
    }


def _print(i: Any, **more: Any) -> dict[str, Any]:
    return {
        "entity": STOCK_ENTRY,
        "template": i["template"],
        "stock_id": i["stock"],
        "rows": [{"document_id": i["document"], "row_id": i["row"], "copies": 1}],
        **more,
    }


async def _queued_job(c: Company) -> str:
    """A print the worker has not taken up."""
    job = await c.ok("POST", f"{API}/jobs", json=_print(await _what(c)))
    return str(job["id"])


async def _job(c: Company) -> str:
    """A finished print."""
    job_id = await _queued_job(c)
    await run_job(c.tenant_id, job_id)
    return job_id


async def _get_unfinished_job(c: Company) -> Prepared:
    return Prepared(
        ids={"job": await _queued_job(c)}, call=lambda i: Call(path={"job_id": i["job"]})
    )


async def _print_job(c: Company) -> Prepared:
    return Prepared(ids=await _what(c), call=lambda i: Call(json=_print(i)))


async def _preview(c: Company) -> Prepared:
    return Prepared(ids=await _what(c), call=lambda i: Call(json=_print(i, show=0)))


async def _get_job(c: Company) -> Prepared:
    return Prepared(ids={"job": await _job(c)}, call=lambda i: Call(path={"job_id": i["job"]}))


async def _rows(c: Company) -> Prepared:
    ids = await _what(c)
    return Prepared(
        ids={"template": ids["template"], "document": ids["document"]},
        call=lambda i: Call(
            json={
                "entity": STOCK_ENTRY,
                "template": i["template"],
                "document_ids": [i["document"]],
            }
        ),
    )


async def _filtered_rows(c: Company) -> Prepared:
    ids = await _what(c)
    return Prepared(
        ids={"document": ids["document"]},
        call=lambda i: Call(
            json={
                "entity": STOCK_ENTRY,
                "template": ids["template"],
                "filters": json.dumps({"field": "id", "op": "in", "value": [i["document"]]}),
            }
        ),
    )


async def _editor_preview(c: Company) -> Prepared:
    ids = await _what(c)
    return Prepared(
        ids={"stock": ids["stock"], "document": ids["document"]},
        call=lambda i: Call(
            json={
                "entity": STOCK_ENTRY,
                "definition": _DEFINITION,
                "stock_id": i["stock"],
                "document_id": i["document"],
            }
        ),
    )


async def _get_template(c: Company) -> Prepared:
    made = await c.once(template)
    return Prepared(ids={"key": made["key"]}, call=lambda i: Call(path={"key": i["key"]}))


async def _put_template(c: Company) -> Prepared:
    made = await template(c)
    body = {**_template_body(c), "version": made["version"]}
    return Prepared(
        ids={"key": made["key"]}, call=lambda i: Call(path={"key": i["key"]}, json=body)
    )


async def _printed(c: Company) -> Prepared:
    await c.once(_job)
    return Prepared(call=lambda _i: Call())


async def _templates(c: Company) -> Prepared:
    await c.once(template)
    return Prepared(call=lambda _i: Call(query={"entity": STOCK_ENTRY}))


async def _fields(c: Company) -> Prepared:
    return Prepared(call=lambda _i: Call(query={"entity": STOCK_ENTRY, "rows": "lines"}))


async def _new_template(c: Company) -> Prepared:
    body = _template_body(c)
    return Prepared(call=lambda _i: Call(json=body))


ROUTES = [
    Attack(f"POST {API}/jobs", _print_job),
    Attack(f"GET {API}/jobs/{{job_id}}", _get_job),
    Attack(f"GET {API}/jobs/{{job_id}}/file", _get_job),
    Attack(
        f"GET {API}/jobs/{{job_id}}",
        _get_unfinished_job,
        done=lambda body: body["status"] == "queued",
    ),
    Attack(f"GET {API}/jobs/{{job_id}}/file", _get_unfinished_job, status=frozenset({404})),
    Attack(f"POST {API}/preview", _preview),
    Attack(f"POST {API}/rows", _rows, done=lambda body: len(body["rows"]) == 1),
    Attack(f"POST {API}/rows", _filtered_rows, done=lambda body: len(body["rows"]) == 1),
    Attack(f"POST {API}/templates/preview", _editor_preview, holds=()),
    Attack(f"GET {API}/templates/{{key}}", _get_template),
    Attack(f"PUT {API}/templates/{{key}}", _put_template, holds=()),
    NoIds(f"GET {API}/jobs", "the caller's print log", _printed),
    NoIds(f"GET {API}/templates", "the company's templates", _templates),
    NoIds(f"POST {API}/templates", "makes a template from names", _new_template, holds=()),
    NoIds(f"GET {API}/entities", "record types, not records"),
    NoIds(f"GET {API}/fields", "fields of a record type", _fields),
]
JOBS = [Job(print_labels, _queued_job, "job_id")]
