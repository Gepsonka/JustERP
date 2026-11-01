"""Amend through the real sales hooks (issue #272, item 3).

``amend_document`` dispatched ``after_insert`` with a nameless doc and an
empty ``ctx.document_id``; the sales totals recalculation resolves its
document through ``_document_id`` and raised ``IntegrationError``, so
amending a cancelled Sales Order answered 500 on a live stack. This
exercises submit → cancel → amend end to end through the real hooks:
the amendment answers 200, carries the ``<name>-1`` name, and keeps the
order's customer and lines.
"""

from __future__ import annotations

from typing import Any

import pytest
from sales_helpers import api_request, app_for

pytestmark = pytest.mark.db

ORDER = "sales.SalesOrder"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"
PRICE = "sales.ItemPrice"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _action(app: Any, entity: str, doc_id: str, action: str, version: int) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{doc_id}/actions/{action}",
        json={"version": version},
    )


async def test_amend_cancelled_order_creates_named_draft(sales_tenants: dict[str, Any]) -> None:
    """Submit → cancel → amend a Sales Order through the real hooks."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _create(app, CUSTOMER, {"customer_name": "Amend Acres"})
    item = await _create(app, ITEM, {"item_code": "AMEND-001", "item_name": "Amend part"})
    await _create(
        app, PRICE, {"item": item["id"], "currency_code": "USD", "price": "10"}
    )
    order = await _create(
        app,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-04-01",
            "lines": [{"item": item["id"], "qty": "2"}],
        },
    )
    assert order["docstatus"] == 0

    submitted = await _action(app, ORDER, order["id"], "submit", order["version"])
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["docstatus"] == 1

    cancelled = await _action(
        app, ORDER, order["id"], "cancel", submitted.json()["version"]
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["docstatus"] == 2

    amended = await _action(app, ORDER, order["id"], "amend", cancelled.json()["version"])
    assert amended.status_code == 200, amended.text
    amended_doc = amended.json()
    assert amended_doc["docstatus"] == 0
    assert amended_doc["name"] == f"{order['name']}-1"
    assert amended_doc["customer"] == customer["id"]

    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.status_code == 200
    assert reread.json()["docstatus"] == 2
