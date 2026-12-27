"""Attacks on the CRM routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from isolation_kit import Attack, Call, Company, NoIds, Prepared

API = "/api/v1/m/crm"


async def customer(c: Company) -> dict[str, Any]:
    return await c.create("crm.Customer", {"customer_name": c.unique("cust-"), "status": "Active"})


async def _convert(c: Company) -> Prepared:
    """A lead converted for a customer the company has already."""
    lead = await c.create("crm.Lead", {"lead_name": c.unique("lead-"), "company": c.unique()})
    existing = await c.once(customer)
    return Prepared(
        ids={"lead": lead["id"], "customer": existing["id"]},
        call=lambda i: Call(
            path={"lead_id": i["lead"]},
            json={"create_customer": False, "customer_id": i["customer"]},
        ),
    )


async def _a_customer(c: Company) -> Prepared:
    await c.once(customer)
    return Prepared(call=lambda _i: Call())


ROUTES = [
    Attack(f"POST {API}/leads/{{lead_id}}/convert", _convert),
    NoIds(f"GET {API}/summary", "counts the caller's customers", _a_customer),
]
