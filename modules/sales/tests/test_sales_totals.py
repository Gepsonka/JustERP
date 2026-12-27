"""Sales totals tests (issue #48).

Server-side totals through the real API: the controller computation
(with the currency's rounding when masterdata is present, plain
2-decimal half-up otherwise), discount and tax math, the line and
header guards (empty lines, zero/negative quantities, out-of-range
percents, missing rates without a price, unordered dates), and the
server-managed fields (client totals are overwritten, status and the
stock link reset on insert and refused on edit).
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from sales_helpers import api_request, app_for, enable_modules

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PRICE = "sales.ItemPrice"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
CURRENCY = "masterdata.Currency"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_customer(app: Any) -> dict[str, Any]:
    return await _create(app, CUSTOMER, {"customer_name": "Totals Co", "status": "Active"})


async def _seed_item(app: Any, code: str) -> dict[str, Any]:
    return await _create(app, ITEM, {"item_code": code, "item_name": f"Item {code}"})


async def _seed_price(
    app: Any, item_id: str, price: str, currency: str = "USD", **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "item": item_id,
        "currency_code": currency,
        "price": price,
        "valid_from": "2020-01-01",
    }
    values.update(overrides)
    return await _create(app, PRICE, values)


async def test_line_math_with_discount_and_tax(sales_tenants: dict[str, Any]) -> None:
    """One line: base less discount plus tax, header sums exact."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-001")

    quotation = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "lines": [
                {
                    "item": item["id"],
                    "qty": "2",
                    "rate": "100",
                    "discount_percent": "10",
                    "tax_rate": "20",
                }
            ],
        },
    )

    line = quotation["lines"][0]
    assert line["amount"] == "216.00"
    assert quotation["subtotal"] == "200.00"
    assert quotation["discount_total"] == "20.00"
    assert quotation["tax_total"] == "36.00"
    assert quotation["grand_total"] == "216.00"


async def test_client_supplied_totals_are_overwritten(sales_tenants: dict[str, Any]) -> None:
    """Totals stay writable for reads but never take: the server recomputes."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-002")

    quotation = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "subtotal": "999.99",
            "grand_total": "1.00",
            "lines": [{"item": item["id"], "qty": "1", "rate": "5", "amount": "0.01"}],
        },
    )

    assert quotation["subtotal"] == "5.00"
    assert quotation["grand_total"] == "5.00"
    assert quotation["lines"][0]["amount"] == "5.00"


async def test_rate_defaults_from_the_price_list(sales_tenants: dict[str, Any]) -> None:
    """Empty rates fill from the latest covering Item Price, per currency."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-003")
    await _seed_price(app, item["id"], "9.99")
    await _seed_price(app, item["id"], "7.50", currency="EUR")

    usd = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "lines": [{"item": item["id"], "qty": "2"}],
        },
    )
    eur = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "currency_code": "EUR",
            "lines": [{"item": item["id"], "qty": "2"}],
        },
    )

    assert usd["lines"][0]["rate"] == "9.99"
    assert usd["grand_total"] == "19.98"
    assert eur["lines"][0]["rate"] == "7.50"
    assert eur["grand_total"] == "15.00"


async def test_missing_rate_without_price_is_refused(sales_tenants: dict[str, Any]) -> None:
    """No price for the item and currency: the line is a 400, nothing stored."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-004")

    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{QUOTATION}",
        json={
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "lines": [{"item": item["id"], "qty": "1"}],
        },
    )

    assert response.status_code == 400
    listed = await api_request(app, "GET", f"/api/v1/resource/{QUOTATION}")
    assert listed.json()["items"] == []


async def test_empty_lines_are_refused(sales_tenants: dict[str, Any]) -> None:
    """A priced document with nothing on it is never valid."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))

    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{QUOTATION}",
        json={"customer": "00000000-0000-0000-0000-000000000000", "valid_until": "2027-01-01"},
    )

    assert response.status_code == 400


async def test_quantity_and_percent_guards(sales_tenants: dict[str, Any]) -> None:
    """Zero/negative quantities and out-of-range percents are 400s."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-005")

    async def refused(lines: list[dict[str, Any]]) -> dict[str, Any]:
        response = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{QUOTATION}",
            json={"customer": customer["id"], "valid_until": "2027-01-01", "lines": lines},
        )
        assert response.status_code == 400, response.text
        error: dict[str, Any] = response.json()["errors"][0]
        return error

    await refused([{"item": item["id"], "qty": "0", "rate": "1"}])
    await refused([{"item": item["id"], "qty": "-1", "rate": "1"}])
    await refused([{"item": item["id"], "qty": "1", "rate": "1", "discount_percent": "101"}])
    # The form shows this at the cell: the reason, and nothing of the value's type.
    error = await refused([{"item": item["id"], "qty": "1", "rate": "-0.0035"}])
    assert error["message"] == "Invalid lines[0].rate: must not be negative."


async def test_a_wrong_item_names_its_line(sales_tenants: dict[str, Any]) -> None:
    """The form marks the cell, so the error says ``lines[1].item``, not ``item``."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    line = {"item": (await _seed_item(app, "ROW-1"))["id"], "qty": "1", "rate": "10"}
    stranger = {**line, "item": str(uuid4())}
    values = {"customer": customer["id"], "order_date": "2026-01-10"}

    refused = await api_request(
        app, "POST", f"/api/v1/resource/{ORDER}", json={**values, "lines": [line, stranger]}
    )
    assert refused.status_code == 400, refused.text
    assert [error["field"] for error in refused.json()["errors"]] == ["lines[1].item"]

    order = await _create(app, ORDER, {**values, "lines": [line]})
    refused = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": order["version"], "lines": [*order["lines"], stranger]},
    )
    assert refused.status_code == 400, refused.text
    assert [error["field"] for error in refused.json()["errors"]] == ["lines[1].item"]


async def test_totals_recompute_on_patch(sales_tenants: dict[str, Any]) -> None:
    """Editing lines recomputes the header (stale totals never persist)."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-006")
    quotation = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert quotation["grand_total"] == "10.00"

    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{QUOTATION}/{quotation['id']}",
        json={
            "version": quotation["version"],
            "lines": [
                {
                    "id": quotation["lines"][0]["id"],
                    "item": item["id"],
                    "qty": "4",
                    "rate": "10",
                }
            ],
        },
    )

    assert patched.status_code == 200, patched.text
    assert patched.json()["grand_total"] == "40.00"


async def test_order_delivery_date_guard(sales_tenants: dict[str, Any]) -> None:
    """The controller refuses a delivery date before the order date."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-007")

    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ORDER}",
        json={
            "customer": customer["id"],
            "order_date": "2026-05-10",
            "delivery_date": "2026-05-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )

    assert response.status_code == 400


async def test_order_status_is_server_managed(sales_tenants: dict[str, Any]) -> None:
    """Supplied statuses reset on insert; edits are refused."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-008")
    order = await _create(
        app,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-05-10",
            "status": "Completed",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert order["status"] == "Draft"

    refused = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": order["version"], "status": "Completed"},
    )
    assert refused.status_code == 400


async def test_stock_entry_link_is_server_managed(sales_tenants: dict[str, Any]) -> None:
    """Supplied stock links reset on insert; edits are refused."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-009")
    warehouse = await _create(app, WAREHOUSE, {"warehouse_name": "Link store"})
    order = await _create(
        app,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-05-10",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    # A bogus link is refused by link validation before the guard runs.
    bogus = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{DELIVERY}",
        json={
            "customer": customer["id"],
            "sales_order": order["id"],
            "posting_date": "2026-05-11",
            "warehouse": warehouse["id"],
            "stock_entry": order["id"],
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert bogus.status_code == 400
    # A real entry id passes link validation but is reset: only the
    # submit hook stamps the link.
    receipt = await _create(
        app,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-05-01",
            "lines": [{"item": item["id"], "qty": "5", "target_warehouse": warehouse["id"]}],
        },
    )
    note = await _create(
        app,
        DELIVERY,
        {
            "customer": customer["id"],
            "sales_order": order["id"],
            "posting_date": "2026-05-11",
            "warehouse": warehouse["id"],
            "stock_entry": receipt["id"],
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert note["stock_entry"] is None

    refused = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{DELIVERY}/{note['id']}",
        json={"version": note["version"], "stock_entry": order["id"]},
    )
    assert refused.status_code == 400


async def test_currency_rounding_follows_masterdata(sales_tenants: dict[str, Any]) -> None:
    """With masterdata enabled, a 0-decimal currency rounds whole units."""
    import asyncpg
    from sales_helpers import ADMIN_DSN

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await enable_modules(admin, sales_tenants["tenant_id"], "masterdata")
    finally:
        await admin.close()
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    jpy = await _create(
        app,
        CURRENCY,
        {
            "code": "JPY",
            "currency_name": "Yen",
            "decimal_places": 0,
            "rounding": "half_up",
            "active": True,
        },
    )
    assert jpy["code"] == "JPY"
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-010")
    await _seed_price(app, item["id"], "10.333", currency="JPY")

    quotation = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "currency_code": "JPY",
            "lines": [{"item": item["id"], "qty": "3"}],
        },
    )

    assert quotation["lines"][0]["amount"] == "31"
    assert quotation["grand_total"] == "31"


async def test_currency_rounding_skips_without_masterdata(
    sales_tenants: dict[str, Any],
) -> None:
    """Without masterdata, the same document rounds plain 2-decimal half-up."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-011")
    await _seed_price(app, item["id"], "10.333", currency="JPY")

    quotation = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "currency_code": "JPY",
            "lines": [{"item": item["id"], "qty": "3"}],
        },
    )

    assert quotation["grand_total"] == "31.00"


async def test_a_repeated_change_of_rows_gets_the_first_answer(
    sales_tenants: dict[str, Any],
) -> None:
    """The totals move the version once more, so it does not tell whose change it was."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "TOT-421")
    line = {"item": item["id"], "qty": "1", "rate": "5"}
    values = {"customer": customer["id"], "valid_until": "2027-01-01", "lines": [line]}
    quotation = await _create(app, QUOTATION, values)
    row = quotation["lines"][0]
    change = {"version": quotation["version"], "lines": [{**line, "id": row["id"], "qty": "3"}]}

    first, again = [
        await api_request(
            app,
            "PATCH",
            f"/api/v1/resource/{QUOTATION}/{quotation['id']}",
            json=change,
            headers={"Idempotency-Key": "rows-421"},
        )
        for _ in range(2)
    ]

    assert first.status_code == 200, first.text
    assert first.json()["version"] > quotation["version"] + 1
    assert first.json()["grand_total"] == "15.00"
    assert again.status_code == 200, again.text
    assert again.headers["Idempotent-Replay"] == "true"
    assert again.json() == first.json()
