"""Quotation to order to delivery notes: no value gets lost (issue #440)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

import asyncpg
import pytest
from sales_helpers import ADMIN_DSN, api_request, app_for, enable_modules

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
TOTALS = ("subtotal", "discount_total", "tax_total", "grand_total")
TERMS = ("item", "rate", "discount_percent", "tax_rate")

#: qty, rate, discount %, tax %, and how the line is delivered.
LINES = (
    ("3", "40", "10", "27", ("1", "1", "1")),
    ("3", "33.335", "0", "27", ("1", "1", "1")),
    ("7", "19.995", "12.5", "5", ("2", "4", "1")),
    ("2.5", "99.99", "7.25", "18", ("0.7", "0.9", "0.9")),
    ("30", "0.335", "0", "0", ("1", "11", "18")),
)


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _act(app: Any, entity: str, document: Mapping[str, Any], action: str) -> dict[str, Any]:
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{document['id']}/actions/{action}",
        json={"version": document["version"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _use_currencies(app: Any, tenants: Mapping[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await enable_modules(admin, tenants["tenant_id"], "masterdata")
    finally:
        await admin.close()
    for code, places in (("USD", 2), ("JPY", 0), ("KWD", 3)):
        await _create(
            app,
            "masterdata.Currency",
            {"code": code, "currency_name": code, "decimal_places": places},
        )


async def _quotation(app: Any, currency: str = "USD") -> dict[str, Any]:
    customer = await _create(app, "crm.Customer", {"customer_name": "Exact Co"})
    items = [
        await _create(app, "inventory.Item", {"item_code": f"EX-{n}", "item_name": f"Item {n}"})
        for n in range(len(LINES))
    ]
    return await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "status": "Accepted",
            "currency_code": currency,
            "lines": [
                {
                    "item": item["id"],
                    "qty": qty,
                    "rate": rate,
                    "discount_percent": discount,
                    "tax_rate": tax,
                }
                for item, (qty, rate, discount, tax, _) in zip(items, LINES, strict=True)
            ],
        },
    )


async def _order(app: Any, currency: str = "USD") -> tuple[dict[str, Any], str]:
    """A submitted order made from a quotation, and a warehouse."""
    quotation = await _quotation(app, currency)
    made = await api_request(
        app, "POST", f"/api/v1/sales/quotations/{quotation['id']}/make-order", json={}
    )
    assert made.status_code == 201, made.text
    order = made.json()
    assert order["currency_code"] == quotation["currency_code"] == currency
    assert _totals(order) == _totals(quotation)
    for line, source in zip(order["lines"], quotation["lines"], strict=True):
        assert {name: line[name] for name in (*TERMS, "qty", "amount")} == {
            name: source[name] for name in (*TERMS, "qty", "amount")
        }
    warehouse = await _create(app, "inventory.Warehouse", {"warehouse_name": "Exact Main"})
    return await _act(app, ORDER, order, "submit"), warehouse["id"]


async def _deliver(
    app: Any, order: Mapping[str, Any], warehouse: str, part: int | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"warehouse": warehouse}
    if part is not None:
        body["lines"] = [
            {"sales_order_line": line["id"], "qty": parts[part]}
            for line, (*_, parts) in zip(order["lines"], LINES, strict=True)
        ]
    made = await api_request(
        app, "POST", f"/api/v1/sales/orders/{order['id']}/make-delivery", json=body
    )
    assert made.status_code == 201, made.text
    return made.json()


def _totals(*documents: Mapping[str, Any]) -> dict[str, Decimal]:
    return {name: sum((Decimal(doc[name]) for doc in documents), Decimal(0)) for name in TOTALS}


def _check_lines(note: Mapping[str, Any], order: Mapping[str, Any]) -> None:
    """Each line has the order's terms, and the lines add up to the totals."""
    sources = {line["id"]: line for line in order["lines"]}
    lines: Sequence[Mapping[str, Any]] = note["lines"]
    for line in lines:
        source = sources[line["sales_order_line"]]
        for name in TERMS:
            if name == "item":
                assert line[name] == source[name]
            else:
                assert Decimal(line[name]) == Decimal(source[name])
    for total, name in (
        ("discount_total", "discount_amount"),
        ("tax_total", "tax_amount"),
        ("grand_total", "amount"),
    ):
        assert sum((Decimal(line[name]) for line in lines), Decimal(0)) == Decimal(note[total])


@pytest.mark.parametrize("currency", ["USD", "JPY", "KWD"])
async def test_order_and_full_delivery_total_the_quotation(
    sales_tenants: dict[str, Any], currency: str
) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    await _use_currencies(app, sales_tenants)
    order, warehouse = await _order(app, currency)
    note = await _deliver(app, order, warehouse)
    assert note["currency_code"] == currency
    assert _totals(note) == _totals(order)
    _check_lines(note, order)


@pytest.mark.parametrize("currency", ["USD", "JPY", "KWD"])
async def test_partial_deliveries_add_up_to_the_order(
    sales_tenants: dict[str, Any], currency: str
) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    await _use_currencies(app, sales_tenants)
    order, warehouse = await _order(app, currency)
    notes = [await _deliver(app, order, warehouse, part) for part in range(3)]
    assert _totals(*notes) == _totals(order)
    for note in notes:
        _check_lines(note, order)


async def test_partial_deliveries_made_at_once_add_up(sales_tenants: dict[str, Any]) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    notes = await asyncio.gather(*(_deliver(app, order, warehouse, part) for part in range(3)))
    assert _totals(*notes) == _totals(order)


async def test_a_replaced_delivery_still_adds_up(sales_tenants: dict[str, Any]) -> None:
    """Delete the first note and deliver the rest again."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    first, second, third = [await _deliver(app, order, warehouse, part) for part in range(3)]
    deleted = await api_request(
        app,
        "DELETE",
        f"/api/v1/resource/{DELIVERY}/{first['id']}",
        json={"version": first["version"]},
    )
    assert deleted.status_code in (200, 204), deleted.text
    again = await _deliver(app, order, warehouse)
    assert _totals(second, third, again) == _totals(order)


async def test_a_delivery_at_another_price_is_priced_on_its_own(
    sales_tenants: dict[str, Any],
) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    first = await _deliver(app, order, warehouse, 0)
    assert first["lines"][1]["amount"] == "42.34"
    second = await _deliver(app, order, warehouse, 1)
    line = second["lines"][1]
    changed = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{DELIVERY}/{second['id']}",
        json={"version": second["version"], "lines": [{"id": line["id"], "rate": "20"}]},
    )
    assert changed.status_code == 200, changed.text
    [kept] = [row for row in changed.json()["lines"] if row["id"] == line["id"]]
    assert kept["amount"] == "25.40"
    # 2 x 33.335 plus tax is 84.67, less the first note's 42.34. The note at
    # another price does not count.
    rest = await _deliver(app, order, warehouse)
    assert rest["lines"][1]["amount"] == "42.33"


async def _one_line_order(app: Any) -> tuple[dict[str, Any], str]:
    """3 x 33.335 plus 27%: a single unit is 33.34, all three are 100.01."""
    customer = await _create(app, "crm.Customer", {"customer_name": "One Co"})
    item = await _create(app, "inventory.Item", {"item_code": "ONE", "item_name": "One"})
    warehouse = await _create(app, "inventory.Warehouse", {"warehouse_name": "One Main"})
    stock = await _create(
        app,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": "10", "target_warehouse": warehouse["id"]}],
        },
    )
    await _act(app, "inventory.StockEntry", stock, "submit")
    order = await _create(
        app,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": "3", "rate": "33.335", "tax_rate": "27"}],
        },
    )
    return await _act(app, ORDER, order, "submit"), warehouse["id"]


async def _note(
    app: Any, order: Mapping[str, Any], warehouse: str, *quantities: str
) -> dict[str, Any]:
    """A delivery note with one row for each of ``quantities``."""
    [line] = order["lines"]
    return await _create(
        app,
        DELIVERY,
        {
            "customer": order["customer"],
            "sales_order": order["id"],
            "posting_date": "2026-02-02",
            "warehouse": warehouse,
            "lines": [
                {
                    "item": line["item"],
                    "qty": qty,
                    "rate": line["rate"],
                    "tax_rate": line["tax_rate"],
                    "sales_order_line": line["id"],
                }
                for qty in quantities
            ],
        },
    )


async def test_a_cancelled_delivery_takes_nothing(sales_tenants: dict[str, Any]) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _one_line_order(app)
    note = await _act(app, DELIVERY, await _note(app, order, warehouse, "1"), "submit")
    await _act(app, DELIVERY, note, "cancel")
    assert _totals(await _deliver(app, order, warehouse)) == _totals(order)


async def test_a_saved_again_delivery_does_not_count_itself(
    sales_tenants: dict[str, Any],
) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _one_line_order(app)
    note = await _note(app, order, warehouse, "1")
    saved = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{DELIVERY}/{note['id']}",
        json={"version": note["version"], "posting_date": "2026-02-03"},
    )
    assert saved.status_code == 200, saved.text
    assert _totals(saved.json()) == _totals(note)


async def test_rows_for_one_order_line_share_it(sales_tenants: dict[str, Any]) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _one_line_order(app)
    assert _totals(await _note(app, order, warehouse, "1", "1", "1")) == _totals(order)
