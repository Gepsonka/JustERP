"""Attacks on the inventory route and documents (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from isolation_kit import Attack, Call, Company, Prepared, Submittable

STOCK_ENTRY = "inventory.StockEntry"


async def item(c: Company) -> dict[str, Any]:
    return await c.create(
        "inventory.Item",
        {
            "item_code": c.unique("item-"),
            "item_name": f"Widget {c.marker}",
            "uom": "pc",
            "is_stock_item": True,
        },
    )


async def warehouse(c: Company) -> dict[str, Any]:
    return await c.create("inventory.Warehouse", {"warehouse_name": c.unique("store-")})


async def receipt_entry(c: Company, qty: str = "5") -> dict[str, Any]:
    """A draft receipt of the company's item into its warehouse."""
    goods = await c.once(item)
    store = await c.once(warehouse)
    return await c.create(
        STOCK_ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": goods["id"], "qty": qty, "target_warehouse": store["id"]}],
        },
    )


async def stocked(c: Company) -> dict[str, str]:
    """The item and the warehouse, with plenty of the one in the other."""
    await c.act(STOCK_ENTRY, await receipt_entry(c, "10000"), "submit")
    goods = await c.once(item)
    store = await c.once(warehouse)
    return {"item": goods["id"], "warehouse": store["id"]}


async def _stock(c: Company) -> Prepared:
    ids = await c.once(stocked)
    return Prepared(
        ids=ids,
        call=lambda i: Call(query={"item": i["item"], "warehouse": i["warehouse"]}),
    )


ROUTES = [Attack("GET /api/v1/inventory/stock", _stock)]

DOCUMENTS = [Submittable(STOCK_ENTRY, receipt_entry)]
