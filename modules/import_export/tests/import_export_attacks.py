"""Attacks on the import and export routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

import json
from typing import Any

from crm_attacks import customer
from isolation_kit import Attack, Call, Company, Ids, Prepared, SharedNames

API = "/api/v1/import_export"
EXPORTED = "crm.Customer"
IMPORTED = "crm.Contact"
_MAPPING = {"contact_name": "contact_name", "customer": "customer"}
#: What a service account needs to export the company's customers.
_SCOPES = {EXPORTED: frozenset({"read", "export"})}


async def _upload(c: Company, of_customer: str, *, contact: str | None = None) -> str:
    """A file with one contact of ``of_customer``, waiting to be run."""
    csv = f"contact_name,customer\n{contact or c.unique('contact-')},{of_customer}\n"
    made = await c.ok(
        "POST",
        f"{API}/import/{IMPORTED}",
        files={"file": ("contacts.csv", csv.encode(), "text/csv")},
    )
    return str(made["job"]["id"])


async def _export_job(c: Company) -> str:
    await c.once(customer)
    made = await c.ok("POST", f"{API}/export/{EXPORTED}", json={})
    return str(made["job_id"])


async def _export(c: Company) -> Prepared:
    record = await c.once(customer)
    return Prepared(
        ids={"customer": record["id"]},
        call=lambda i: Call(
            path={"entity": EXPORTED},
            json={"filters": json.dumps({"field": "id", "op": "in", "value": [i["customer"]]})},
        ),
    )


async def _export_status(c: Company) -> Prepared:
    return Prepared(
        ids={"job": await _export_job(c)},
        call=lambda i: Call(path={"entity": EXPORTED, "job_id": i["job"]}),
    )


async def _new_import(c: Company) -> Prepared:
    record = await c.once(customer)
    csv = f"contact_name,customer\n{c.unique('contact-')},{record['id']}\n"
    return Prepared(
        call=lambda _i: Call(
            path={"entity": IMPORTED},
            files={"file": ("contacts.csv", csv.encode(), "text/csv")},
        )
    )


async def _import_job(c: Company) -> Prepared:
    record = await c.once(customer)
    return Prepared(
        ids={"job": await _upload(c, record["id"])},
        call=lambda i: Call(path={"entity": IMPORTED, "job_id": i["job"]}),
    )


async def _failed_rows(c: Company) -> Prepared:
    """A run with a refused row, so there is an error file."""
    job = await _upload(c, "no-customer")
    await c.ok("POST", f"{API}/import/{IMPORTED}/{job}/run", json={"column_mapping": _MAPPING})
    return Prepared(
        ids={"job": job}, call=lambda i: Call(path={"entity": IMPORTED, "job_id": i["job"]})
    )


async def _mapped(c: Company) -> Prepared:
    record = await c.once(customer)
    return Prepared(
        ids={"job": await _upload(c, record["id"])},
        call=lambda i: Call(
            path={"entity": IMPORTED, "job_id": i["job"]}, json={"column_mapping": _MAPPING}
        ),
    )


async def _rows_with_a_link(c: Company) -> Prepared:
    """The customer's id is in the uploaded file, not in the request about it."""
    record = await c.once(customer)
    # The preview shows the rows, so two answers are only the same for the same contact.
    contact = c.unique("contact-")

    async def call(i: Ids) -> Call:
        job = await _upload(c, i["customer"], contact=contact)
        return Call(
            path={"entity": IMPORTED, "job_id": job},
            json={"column_mapping": _MAPPING},
            planted=i["customer"],
        )

    return Prepared(ids={"customer": record["id"]}, call=call)


def _one_created(body: Any) -> bool:
    return bool(body["summary"]["created"] == 1)


def _one_valid(body: Any) -> bool:
    return bool(body["validation"]["valid"] == 1)


ROUTES = [
    Attack(
        f"POST {API}/export/{{entity}}",
        _export,
        account=_SCOPES,
        done=lambda body: body["summary"]["rows"] == 1,
        holds=("json.filters.value[]",),
    ),
    Attack(f"GET {API}/export/{{entity}}/{{job_id}}", _export_status, account=_SCOPES),
    Attack(f"GET {API}/export/{{entity}}/{{job_id}}/download", _export_status, account=_SCOPES),
    SharedNames(f"POST {API}/import/{{entity}}", "a file of one record type", _new_import),
    Attack(f"GET {API}/import/{{entity}}/{{job_id}}", _import_job),
    Attack(f"GET {API}/import/{{entity}}/{{job_id}}/errors", _failed_rows),
    # The ids an import works on are in its file.
    Attack(f"POST {API}/import/{{entity}}/{{job_id}}/preview", _mapped, done=_one_valid, holds=()),
    Attack(f"POST {API}/import/{{entity}}/{{job_id}}/preview", _rows_with_a_link, done=_one_valid),
    Attack(f"POST {API}/import/{{entity}}/{{job_id}}/run", _mapped, done=_one_created, holds=()),
    Attack(f"POST {API}/import/{{entity}}/{{job_id}}/run", _rows_with_a_link, done=_one_created),
]
