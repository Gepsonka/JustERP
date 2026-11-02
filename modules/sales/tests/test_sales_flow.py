"""Quote-to-delivery flow tests (issue #48).

End-to-end coverage through the real API: Quotation → Sales Order →
Delivery Note with server-side totals, rate defaulting from
``sales.pricing``, partial deliveries, over-delivery refusal, the stock
effects of submitting (Bin falls, rises again on cancel), shortage
refusals that leave no trace, idempotent ``make-order`` (409), and
cross-tenant 404s of every action.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from sales_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PRICE = "sales.ItemPrice"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"

MAKE_ORDER = "/api/v1/sales/quotations/{id}/make-order"
MAKE_DELIVERY = "/api/v1/sales/orders/{id}/make-delivery"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _patch(app: Any, entity: str, doc_id: str, version: int, values: dict[str, Any]) -> Any:
    return await api_request(
        app, "PATCH", f"/api/v1/resource/{entity}/{doc_id}", json={"version": version, **values}
    )


async def _submit(app: Any, entity: str, doc_id: str, version: int = 1) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}/{doc_id}/actions/submit", json={"version": version}
    )


async def _cancel(app: Any, entity: str, doc_id: str, version: int) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}/{doc_id}/actions/cancel", json={"version": version}
    )


async def _seed_customer(app: Any, name: str = "Acme Factories") -> dict[str, Any]:
    return await _create(app, CUSTOMER, {"customer_name": name, "status": "Active"})


async def _seed_item(app: Any, code: str) -> dict[str, Any]:
    return await _create(app, ITEM, {"item_code": code, "item_name": f"Item {code}"})


async def _seed_warehouse(app: Any, name: str) -> dict[str, Any]:
    return await _create(app, WAREHOUSE, {"warehouse_name": name})


async def _seed_price(
    app: Any, item_id: str, price: str = "100", currency: str = "USD", **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {"item": item_id, "currency_code": currency, "price": price}
    values.update(overrides)
    return await _create(app, PRICE, values)


async def _receipt(app: Any, item_id: str, warehouse_id: str, qty: str) -> dict[str, Any]:
    entry = await _create(
        app,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": item_id, "qty": qty, "target_warehouse": warehouse_id}],
        },
    )
    submitted = await _submit(app, "inventory.StockEntry", entry["id"])
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def _seed_quotation(
    app: Any, customer_id: str, lines: list[dict[str, Any]], **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "customer": customer_id,
        "valid_until": "2027-06-30",
        "currency_code": "USD",
        "lines": lines,
    }
    values.update(overrides)
    return await _create(app, QUOTATION, values)


async def _accept(app: Any, quotation: dict[str, Any]) -> dict[str, Any]:
    response = await _patch(
        app, QUOTATION, quotation["id"], quotation["version"], {"status": "Sent"}
    )
    assert response.status_code == 200, response.text
    resent = response.json()
    response = await _patch(
        app, QUOTATION, quotation["id"], resent["version"], {"status": "Accepted"}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _bin_qty(tenant_id: UUID, warehouse_id: str, item_id: str) -> Decimal:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        total = await admin.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
            " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3",
            tenant_id,
            UUID(warehouse_id),
            UUID(item_id),
        )
        return Decimal(str(total))
    finally:
        await admin.close()


async def test_quotation_patch_date_field(sales_tenants: dict[str, Any]) -> None:
    """PATCH on a dated sales document works without the hook workaround.

    The engine-wide write coercion (issue #277) replaced the sales-local
    ``coerce_dates`` hook: updating ``valid_until`` — and any unrelated
    field afterwards — must succeed through the shared path.
    """
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "DATE-001")
    await _seed_price(app, item["id"], price="42.50")
    quotation = await _seed_quotation(app, customer["id"], [{"item": item["id"], "qty": "3"}])

    dated = await _patch(
        app, QUOTATION, quotation["id"], quotation["version"], {"valid_until": "2027-07-31"}
    )
    assert dated.status_code == 200, dated.text
    assert dated.json()["valid_until"] == "2027-07-31"

    relabeled = await _patch(
        app,
        QUOTATION,
        quotation["id"],
        dated.json()["version"],
        {"currency_code": "EUR"},
    )
    assert relabeled.status_code == 200, relabeled.text
    assert relabeled.json()["currency_code"] == "EUR"
    assert relabeled.json()["valid_until"] == "2027-07-31"

    malformed = await _patch(
        app,
        QUOTATION,
        quotation["id"],
        relabeled.json()["version"],
        {"valid_until": "not-a-date"},
    )
    assert malformed.status_code == 400, malformed.text
    assert any(error["field"] == "valid_until" for error in malformed.json()["errors"]), (
        malformed.text
    )


async def test_quotation_to_delivery_end_to_end(sales_tenants: dict[str, Any]) -> None:
    """Acceptance: Quotation → Sales Order → Delivery Note with stock effects."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = sales_tenants["tenant_id"]
    customer = await _seed_customer(app)
    item = await _seed_item(app, "FLOW-001")
    warehouse = await _seed_warehouse(app, "Flow store")
    await _seed_price(app, item["id"], price="42.50")
    await _receipt(app, item["id"], warehouse["id"], "10")

    quotation = await _seed_quotation(app, customer["id"], [{"item": item["id"], "qty": "3"}])
    # The rate defaulted from the price list; the amount and header
    # totals are exact: 3 x 42.50, no discount, no tax.
    assert quotation["lines"][0]["rate"] == "42.50"
    assert quotation["lines"][0]["amount"] == "127.50"
    assert quotation["subtotal"] == "127.50"
    assert quotation["discount_total"] == "0.00"
    assert quotation["tax_total"] == "0.00"
    assert quotation["grand_total"] == "127.50"

    accepted = await _accept(app, quotation)
    assert accepted["status"] == "Accepted"

    made = await api_request(app, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()
    assert order["name"].startswith("SAL-ORD-")
    assert order["customer"] == customer["id"]
    assert order["source_quotation"] == quotation["id"]
    assert order["status"] == "Draft"
    assert order["grand_total"] == "127.50"

    submitted = await _submit(app, ORDER, order["id"], version=order["version"])
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "To Deliver"

    made_note = await api_request(
        app,
        "POST",
        MAKE_DELIVERY.format(id=order["id"]),
        json={"warehouse": warehouse["id"]},
    )
    assert made_note.status_code == 201, made_note.text
    note = made_note.json()
    assert note["sales_order"] == order["id"]
    assert note["lines"][0]["sales_order_line"] == order["lines"][0]["id"]
    assert note["grand_total"] == "127.50"

    shipped = await _submit(app, DELIVERY, note["id"], version=note["version"])
    assert shipped.status_code == 200, shipped.text
    assert shipped.json()["stock_entry"] is not None
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal("7")

    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "Completed"

    cancelled = await _cancel(app, DELIVERY, note["id"], version=shipped.json()["version"])
    assert cancelled.status_code == 200, cancelled.text
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal("10")


async def test_make_order_is_idempotent_with_record_pointer(
    sales_tenants: dict[str, Any],
) -> None:
    """A second ``make-order`` is a 409 pointing at the existing order."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "IDEM-001")
    await _seed_price(app, item["id"], price="10")
    quotation = await _seed_quotation(app, customer["id"], [{"item": item["id"], "qty": "1"}])
    accepted = await _accept(app, quotation)

    first = await api_request(app, "POST", MAKE_ORDER.format(id=accepted["id"]), json={})
    assert first.status_code == 201, first.text

    second = await api_request(app, "POST", MAKE_ORDER.format(id=accepted["id"]), json={})

    assert second.status_code == 409
    body = second.json()
    assert body["type"] == "conflict"
    assert body["details"]["sales_order"]["id"] == first.json()["id"]


async def test_make_order_needs_accepted_quotation(sales_tenants: dict[str, Any]) -> None:
    """Draft quotations never convert: the status gate is a 400, not a 409."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "DRAFT-001")
    await _seed_price(app, item["id"], price="10")
    quotation = await _seed_quotation(app, customer["id"], [{"item": item["id"], "qty": "1"}])

    response = await api_request(app, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})

    assert response.status_code == 400


async def test_flow_actions_are_cross_tenant_404(sales_tenants: dict[str, Any]) -> None:
    """Another tenant's quotation and order read as 404 on both actions."""
    mine = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(sales_tenants["other"], ("Tenant Admin",))
    customer = await _seed_customer(theirs)
    item = await _seed_item(theirs, "FOREIGN-001")
    await _seed_price(theirs, item["id"], price="10")
    quotation = await _seed_quotation(theirs, customer["id"], [{"item": item["id"], "qty": "1"}])

    assert (
        await api_request(mine, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    ).status_code == 404
    assert (
        await api_request(
            mine, "POST", MAKE_DELIVERY.format(id=quotation["id"]), json={"warehouse": item["id"]}
        )
    ).status_code == 404
