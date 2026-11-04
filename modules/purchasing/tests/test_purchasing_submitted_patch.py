"""Submitted-document PATCH regression tests (issue #278).

The purchase totals ``after_update`` hook rewrote child rows on every
PATCH; on a submitted order the child lifecycle guard refused that
write (500). Totals now freeze at submit — the hook skips non-draft
parents — so an ``allow_on_submit`` PATCH succeeds with lines and
totals untouched, while frozen fields still 400.
"""

from __future__ import annotations

from typing import Any

import pytest
from purchasing_helpers import api_request, app_for

pytestmark = pytest.mark.db

SUPPLIER = "purchasing.Supplier"
ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"

MAKE_RECEIPT = "/api/v1/purchasing/orders/{id}/make-receipt"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _transition(
    app: Any, entity: str, document_id: str, action: str, version: int, **extra: Any
) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{document_id}/actions/{action}",
        json={"version": version, **extra},
    )


async def _approve(app: Any, order: dict[str, Any]) -> dict[str, Any]:
    pending = await _transition(app, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await _transition(app, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text
    return approved.json()


def _line_snapshot(lines: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(line["id"], line["item"], line["qty"], line["rate"], line["amount"]) for line in lines]


def _totals_snapshot(doc: dict[str, Any]) -> tuple[Any, ...]:
    return (doc["subtotal"], doc["tax_total"], doc["grand_total"], doc["approval_cents"])


async def test_submitted_order_allow_on_submit_noop_keeps_totals(
    purchasing_tenants: dict[str, Any],
) -> None:
    """PATCH of the allow_on_submit status (unchanged) succeeds; lines and totals freeze."""
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    supplier = await _create(manager, SUPPLIER, {"supplier_name": "SUB278 Supply"})
    item = await _create(manager, ITEM, {"item_code": "SUB278-W", "item_name": "SUB278 widget"})
    await _create(manager, WAREHOUSE, {"warehouse_name": "SUB278 Main"})
    order = await _create(
        manager,
        ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": item["id"], "qty": "10", "rate": "100", "tax_rate": "10"}],
        },
    )
    approved = await _approve(manager, order)
    assert approved["docstatus"] == 1
    assert approved["status"] == "To Receive"

    lines_before = _line_snapshot(approved["lines"])
    totals_before = _totals_snapshot(approved)

    # ``status`` is the only allow_on_submit field; echoing it back is the
    # only PATCH the frozen gate permits, and it must not rewrite children.
    patched = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": approved["version"], "status": approved["status"]},
    )
    assert patched.status_code == 200, patched.text
    after = patched.json()
    assert _line_snapshot(after["lines"]) == lines_before
    assert _totals_snapshot(after) == totals_before


async def test_submitted_order_frozen_fields_are_400(
    purchasing_tenants: dict[str, Any],
) -> None:
    """Frozen fields and engine-managed status changes stay 400, never 500."""
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    supplier = await _create(manager, SUPPLIER, {"supplier_name": "FROZ278 Supply"})
    item = await _create(manager, ITEM, {"item_code": "FROZ278-W", "item_name": "FROZ278 widget"})
    await _create(manager, WAREHOUSE, {"warehouse_name": "FROZ278 Main"})
    order = await _create(
        manager,
        ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": item["id"], "qty": "10", "rate": "100", "tax_rate": "10"}],
        },
    )
    approved = await _approve(manager, order)

    frozen = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": approved["version"], "required_by_date": "2027-01-01"},
    )
    assert frozen.status_code == 400, frozen.text

    moved = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": approved["version"], "status": "Completed"},
    )
    assert moved.status_code == 400, moved.text


async def test_submitted_receipt_patch_stays_frozen(
    purchasing_tenants: dict[str, Any],
) -> None:
    """PATCH on a submitted receipt is 400 (no allow_on_submit fields), not 500."""
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    supplier = await _create(manager, SUPPLIER, {"supplier_name": "RCT278 Supply"})
    item = await _create(manager, ITEM, {"item_code": "RCT278-W", "item_name": "RCT278 widget"})
    warehouse = await _create(manager, WAREHOUSE, {"warehouse_name": "RCT278 Main"})
    order = await _approve(
        manager,
        await _create(
            manager,
            ORDER,
            {
                "supplier": supplier["id"],
                "order_date": "2026-03-01",
                "lines": [{"item": item["id"], "qty": "10", "rate": "100", "tax_rate": "10"}],
            },
        ),
    )
    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": warehouse["id"], "posting_date": "2026-03-05"},
    )
    assert made.status_code == 201, made.text
    receipt_id = made.json()["receipt"]["id"]
    submitted = await _transition(manager, RECEIPT, receipt_id, "submit", 1)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["docstatus"] == 1
    assert submitted.json()["stock_entry"] is not None

    refused = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{RECEIPT}/{receipt_id}",
        json={"version": submitted.json()["version"], "posting_date": "2026-03-06"},
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["status"] != 500
