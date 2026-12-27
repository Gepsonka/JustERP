"""Attacks on the printing routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

import json
from typing import Any

from erp_printing.jobs import render_batch, render_pdf
from inventory_attacks import STOCK_ENTRY, receipt_entry
from isolation_kit import Attack, Call, Company, Job, NoIds, Prepared
from printing_helpers import work

API = "/api/v1/m/printing"
#: Renders without the PDF library.
ENVIRONMENT = {"PRINTING_PDF_BACKEND": "test-double"}


def _format_body(c: Company) -> dict[str, Any]:
    return {
        "entity": STOCK_ENTRY,
        "title": c.unique("format-"),
        "template": "<p>{{ doc.name }}</p>",
    }


async def new_format(c: Company) -> dict[str, Any]:
    return await c.ok("POST", f"{API}/formats", json=_format_body(c))  # type: ignore[no-any-return]


async def _document(c: Company) -> str:
    """A posted stock entry, to print."""
    entry = await c.act(STOCK_ENTRY, await receipt_entry(c), "submit")
    return str(entry["id"])


async def _format_and_document(c: Company) -> dict[str, str]:
    made = await c.once(new_format)
    return {"format": made["id"], "document": await c.once(_document)}


async def _new_print(c: Company) -> dict[str, str]:
    """A format and a document nothing has printed: the print is a new job."""
    made = await c.once(new_format)
    return {"format": made["id"], "document": await _document(c)}


async def _queued_job(c: Company) -> str:
    """A print the worker has not taken up."""
    ids = await _new_print(c)
    job = await c.ok(
        "POST",
        f"{API}/formats/{ids['format']}/render",
        json={"entity": STOCK_ENTRY, "document_id": ids["document"]},
    )
    return str(job["job_id"])


async def _job(c: Company) -> str:
    """A finished print with a file to fetch."""
    job_id = await _queued_job(c)
    await work(c.tenant_id, job_id)
    return job_id


async def _queued_batch(c: Company) -> str:
    ids = await _new_print(c)
    batch = await c.ok(
        "POST",
        f"{API}/batches/render",
        json={
            "entity": STOCK_ENTRY,
            "document_ids": [ids["document"]],
            "format_id": ids["format"],
        },
    )
    return str(batch["batch_id"])


async def _batch(c: Company) -> str:
    batch_id = await _queued_batch(c)
    await work(c.tenant_id, batch_id, batch=True)
    return batch_id


async def _get_unfinished_job(c: Company) -> Prepared:
    return Prepared(
        ids={"job": await _queued_job(c)}, call=lambda i: Call(path={"job_id": i["job"]})
    )


async def _get_unfinished_batch(c: Company) -> Prepared:
    return Prepared(
        ids={"batch": await _queued_batch(c)}, call=lambda i: Call(path={"batch_id": i["batch"]})
    )


async def _get_format(c: Company) -> Prepared:
    made = await c.once(new_format)
    return Prepared(
        ids={"format": made["id"]}, call=lambda i: Call(path={"format_id": i["format"]})
    )


async def _patch_format(c: Company) -> Prepared:
    made = await new_format(c)
    title = c.unique("renamed-")
    return Prepared(
        ids={"format": made["id"]},
        call=lambda i: Call(path={"format_id": i["format"]}, json={"title": title}),
    )


async def _delete_format(c: Company) -> Prepared:
    made = await new_format(c)
    return Prepared(
        ids={"format": made["id"]}, call=lambda i: Call(path={"format_id": i["format"]})
    )


async def _restore_format(c: Company) -> Prepared:
    made = await new_format(c)
    await c.ok("PATCH", f"{API}/formats/{made['id']}", json={"template": "<p>changed</p>"})
    return Prepared(
        ids={"format": made["id"]},
        call=lambda i: Call(path={"format_id": i["format"]}, json={"version": 1}),
    )


def _queued(body: Any) -> bool:
    return bool(body["status"] == "queued")


def _with_a_document(extra: dict[str, Any]) -> Any:
    async def prepare(c: Company) -> Prepared:
        return Prepared(
            ids=await _format_and_document(c),
            call=lambda i: Call(
                path={"format_id": i["format"]},
                json={"entity": STOCK_ENTRY, "document_id": i["document"], **extra},
            ),
        )

    return prepare


async def _render_batch(c: Company) -> Prepared:
    return Prepared(
        ids=await _format_and_document(c),
        call=lambda i: Call(
            json={
                "entity": STOCK_ENTRY,
                "document_ids": [i["document"]],
                "format_id": i["format"],
            }
        ),
    )


async def _get_job(c: Company) -> Prepared:
    return Prepared(ids={"job": await _job(c)}, call=lambda i: Call(path={"job_id": i["job"]}))


async def _get_batch(c: Company) -> Prepared:
    return Prepared(
        ids={"batch": await _batch(c)}, call=lambda i: Call(path={"batch_id": i["batch"]})
    )


async def _render_list(c: Company) -> Prepared:
    return Prepared(
        ids={"document": await c.once(_document)},
        call=lambda i: Call(
            json={
                "entity": STOCK_ENTRY,
                "filters": json.dumps({"field": "id", "op": "in", "value": [i["document"]]}),
            }
        ),
    )


async def _choices(c: Company) -> Prepared:
    await c.once(new_format)
    return Prepared(
        ids={"document": await c.once(_document)},
        call=lambda i: Call(query={"entity": STOCK_ENTRY, "document_id": i["document"]}),
    )


async def _printed(c: Company) -> Prepared:
    await c.once(_job)
    return Prepared(call=lambda _i: Call())


async def _formats(c: Company) -> Prepared:
    await c.once(new_format)
    return Prepared(call=lambda _i: Call(query={"entity": STOCK_ENTRY}))


async def _new_format(c: Company) -> Prepared:
    body = _format_body(c)
    return Prepared(call=lambda _i: Call(json=body))


ROUTES = [
    Attack(f"GET {API}/formats/{{format_id}}", _get_format),
    Attack(f"PATCH {API}/formats/{{format_id}}", _patch_format),
    Attack(f"DELETE {API}/formats/{{format_id}}", _delete_format),
    Attack(f"GET {API}/formats/{{format_id}}/versions", _get_format),
    Attack(f"POST {API}/formats/{{format_id}}/restore", _restore_format),
    Attack(f"POST {API}/formats/{{format_id}}/html", _with_a_document({})),
    Attack(f"POST {API}/formats/{{format_id}}/preview", _with_a_document({"sample": False})),
    Attack(f"POST {API}/formats/{{format_id}}/render", _with_a_document({})),
    Attack(f"GET {API}/jobs/{{job_id}}", _get_job),
    Attack(f"GET {API}/jobs/{{job_id}}", _get_unfinished_job, done=_queued),
    Attack(f"POST {API}/batches/render", _render_batch),
    Attack(f"GET {API}/batches/{{batch_id}}", _get_batch),
    Attack(f"GET {API}/batches/{{batch_id}}", _get_unfinished_batch, done=_queued),
    Attack(f"POST {API}/lists/render", _render_list),
    Attack(f"GET {API}/formats/choices", _choices),
    NoIds(f"GET {API}/formats", "the company's formats", _formats),
    NoIds(f"POST {API}/formats", "makes a format from text", _new_format),
    NoIds(f"GET {API}/formats/fields", "fields of a record type", _formats),
    NoIds(f"GET {API}/logs", "the company's print log", _printed),
]
JOBS = [Job(render_pdf, _queued_job, "job_id"), Job(render_batch, _queued_batch, "batch_id")]
