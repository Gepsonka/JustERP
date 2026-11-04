"""Submitted-document PATCH regression tests (issue #278).

Saving an ``allow_on_submit`` field on a submitted Sales Order used to
return 500: the ``after_update`` totals hook rewrote the child rows and
the child lifecycle guard refused the write. Totals now freeze at
submit — the hook skips non-draft parents — so the PATCH succeeds and
lines plus totals stay untouched, while frozen fields still 400.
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


async def _submit(app: Any, entity: str, doc_id: str, version: int) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}/{doc_id}/actions/submit", json={"version": version}
    )


async def _seed_order(app: Any, tag: str = "SUB278") -> dict[str, Any]:
    customer = await _create(app, CUSTOMER, {"customer_name": f"{tag} Co", "status": "Active"})
    item = await _create(app, ITEM, {"item_code": f"{tag}-W", "item_name": f"{tag} widget"})
    await _create(
        app, "sales.ItemPrice", {"item": item["id"], "currency_code": "USD", "price": "42.50"}
    )
    quotation = await _create(
        app,
        QUOTATION,
        {
            "customer": customer["id"],
            "valid_until": "2027-06-30",
            "currency_code": "USD",
            "lines": [{"item": item["id"], "qty": "3"}],
        },
    )
    sent = await _patch(app, QUOTATION, quotation["id"], quotation["version"], {"status": "Sent"})
    assert sent.status_code == 200, sent.text
    accepted = await _patch(
        app, QUOTATION, quotation["id"], sent.json()["version"], {"status": "Accepted"}
    )
    assert accepted.status_code == 200, accepted.text
    made = await api_request(app, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    return made.json()


def _line_snapshot(lines: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(line["id"], line["item"], line["qty"], line["rate"], line["amount"]) for line in lines]


def _totals_snapshot(doc: dict[str, Any]) -> tuple[Any, ...]:
    return (doc["subtotal"], doc["discount_total"], doc["tax_total"], doc["grand_total"])


async def test_submitted_order_allow_on_submit_patch_keeps_totals(
    sales_tenants: dict[str, Any],
) -> None:
    """PATCH delivery_date on a submitted order succeeds; lines and totals freeze."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order = await _seed_order(app)
    submitted = await _submit(app, ORDER, order["id"], version=order["version"])
    assert submitted.status_code == 200, submitted.text
    before = submitted.json()
    assert before["docstatus"] == 1

    lines_before = _line_snapshot(before["lines"])
    totals_before = _totals_snapshot(before)

    patched = await _patch(
        app, ORDER, order["id"], before["version"], {"delivery_date": "2027-01-15"}
    )
    assert patched.status_code == 200, patched.text
    after = patched.json()
    assert after["delivery_date"] == "2027-01-15"
    assert _line_snapshot(after["lines"]) == lines_before
    assert _totals_snapshot(after) == totals_before


async def test_submitted_order_frozen_field_is_400(sales_tenants: dict[str, Any]) -> None:
    """PATCH of a frozen field on a submitted order is 400, never 500."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order = await _seed_order(app, tag="FROZ278")
    submitted = await _submit(app, ORDER, order["id"], version=order["version"])
    assert submitted.status_code == 200, submitted.text

    refused = await _patch(
        app, ORDER, order["id"], submitted.json()["version"], {"order_date": "2027-02-01"}
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["status"] != 500


async def test_submitted_delivery_note_patch_stays_frozen(sales_tenants: dict[str, Any]) -> None:
    """PATCH on a submitted delivery note is 400 (no allow_on_submit fields), not 500."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = sales_tenants["tenant_id"]
    order = await _seed_order(app, tag="DN278")
    submitted_order = await _submit(app, ORDER, order["id"], version=order["version"])
    assert submitted_order.status_code == 200, submitted_order.text

    warehouse = await _create(app, WAREHOUSE, {"warehouse_name": "DN278 Main"})
    item_id = order["lines"][0]["item"]
    receipt = await _create(
        app,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": item_id, "qty": "10", "target_warehouse": warehouse["id"]}],
        },
    )
    receipted = await _submit(app, "inventory.StockEntry", receipt["id"], receipt["version"])
    assert receipted.status_code == 200, receipted.text

    made = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert made.status_code == 201, made.text
    note = made.json()
    shipped = await _submit(app, DELIVERY, note["id"], version=note["version"])
    assert shipped.status_code == 200, shipped.text
    assert shipped.json()["docstatus"] == 1

    refused = await _patch(
        app, DELIVERY, note["id"], shipped.json()["version"], {"notes": "late edit"}
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["status"] != 500

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        bin_qty = await admin.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
            " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3",
            tenant_id,
            UUID(warehouse["id"]),
            UUID(item_id),
        )
        assert Decimal(str(bin_qty)) == Decimal("7")
    finally:
        await admin.close()
