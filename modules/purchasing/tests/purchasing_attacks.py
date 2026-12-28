"""Attacks on the purchasing routes and documents (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from inventory_attacks import item, warehouse
from isolation_kit import Attack, Call, Company, Different, Prepared, Submittable

API = "/api/v1/purchasing"
ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"


async def supplier(c: Company) -> dict[str, Any]:
    return await c.create("purchasing.Supplier", {"supplier_name": c.unique("supp-")})


async def order(c: Company) -> dict[str, Any]:
    seller = await c.once(supplier)
    goods = await c.once(item)
    return await c.create(
        ORDER,
        {
            "supplier": seller["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": goods["id"], "qty": "4", "rate": "10"}],
        },
    )


async def approved_order(c: Company) -> dict[str, Any]:
    pending = await c.act(ORDER, await order(c), "Submit for Approval")
    return await c.act(ORDER, pending, "Approve")


async def receipt(c: Company) -> dict[str, Any]:
    """A draft receipt made from an approved order."""
    store = await c.once(warehouse)
    source = await approved_order(c)
    made = await c.ok(
        "POST", f"{API}/orders/{source['id']}/make-receipt", json={"warehouse": store["id"]}
    )
    return made["receipt"]  # type: ignore[no-any-return]


async def _make_receipt(c: Company) -> Prepared:
    store = await c.once(warehouse)
    source = await approved_order(c)
    return Prepared(
        ids={"order": source["id"], "line": source["lines"][0]["id"], "warehouse": store["id"]},
        call=lambda i: Call(
            path={"order_id": i["order"]},
            json={
                "warehouse": i["warehouse"],
                "lines": [{"purchase_order_line": i["line"], "qty": "1"}],
            },
        ),
    )


async def _related(c: Company) -> Prepared:
    store = await c.once(warehouse)
    source = await approved_order(c)
    await c.ok("POST", f"{API}/orders/{source['id']}/make-receipt", json={"warehouse": store["id"]})
    return Prepared(ids={"order": source["id"]}, call=lambda i: Call(path={"order_id": i["order"]}))


async def _own_limit(c: Company) -> None:
    await c.set_settings("purchasing.PurchasingSettings", {"approval_limit": "90000"})


async def _limit_of_an_order(c: Company) -> int:
    return int((await order(c))["approval_limit_cents"])


DIFFERENT = [Different("approval limit", _own_limit, _limit_of_an_order, 10_000_000)]

ROUTES = [
    Attack(f"POST {API}/orders/{{order_id}}/make-receipt", _make_receipt),
    Attack(f"GET {API}/orders/{{order_id}}/related", _related),
]

DOCUMENTS = [
    Submittable(ORDER, order, ("Submit for Approval", "Approve", "Cancel", "amend")),
    Submittable(RECEIPT, receipt),
]
