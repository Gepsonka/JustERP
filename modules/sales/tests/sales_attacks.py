"""Attacks on the sales routes and documents (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from crm_attacks import customer
from inventory_attacks import item, stocked
from isolation_kit import Attack, Call, Company, Prepared, Submittable

API = "/api/v1/sales"
QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"


async def _lines(c: Company) -> list[dict[str, str]]:
    goods = await c.once(item)
    return [{"item": goods["id"], "qty": "2", "rate": "10"}]


async def order(c: Company) -> dict[str, Any]:
    """A draft sales order for two of the company's item."""
    buyer = await c.once(customer)
    return await c.create(
        ORDER, {"customer": buyer["id"], "order_date": "2026-03-02", "lines": await _lines(c)}
    )


async def submitted_order(c: Company) -> dict[str, Any]:
    return await c.act(ORDER, await order(c), "submit")


async def delivery(c: Company) -> dict[str, Any]:
    """A draft delivery note made from a submitted order, with stock to post."""
    stock = await c.once(stocked)
    source = await submitted_order(c)
    made = await c.ok(
        "POST",
        f"{API}/orders/{source['id']}/make-delivery",
        json={"warehouse": stock["warehouse"]},
    )
    return made  # type: ignore[no-any-return]


async def _make_order(c: Company) -> Prepared:
    buyer = await c.once(customer)
    quotation = await c.create(
        QUOTATION,
        {
            "customer": buyer["id"],
            "valid_until": "2027-06-30",
            "currency_code": "USD",
            "lines": await _lines(c),
        },
    )
    for status in ("Sent", "Accepted"):
        quotation = await c.ok(
            "PATCH",
            f"/api/v1/resource/{QUOTATION}/{quotation['id']}",
            json={"version": quotation["version"], "status": status},
        )
    return Prepared(
        ids={"quotation": quotation["id"]},
        call=lambda i: Call(path={"quotation_id": i["quotation"]}, json={}),
    )


async def _make_delivery(c: Company) -> Prepared:
    stock = await c.once(stocked)
    source = await submitted_order(c)
    return Prepared(
        ids={
            "order": source["id"],
            "line": source["lines"][0]["id"],
            "warehouse": stock["warehouse"],
        },
        call=lambda i: Call(
            path={"order_id": i["order"]},
            json={
                "warehouse": i["warehouse"],
                "lines": [{"sales_order_line": i["line"], "qty": "1"}],
            },
        ),
    )


ROUTES = [
    Attack(f"POST {API}/quotations/{{quotation_id}}/make-order", _make_order),
    Attack(f"POST {API}/orders/{{order_id}}/make-delivery", _make_delivery),
]

DOCUMENTS = [Submittable(ORDER, order), Submittable(DELIVERY, delivery)]
