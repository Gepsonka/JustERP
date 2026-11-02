"""Bin generic-read projection pins (issue #274).

``inventory.Bin`` is the read-only balance cache of the stock ledger: every
field (``warehouse``, ``item``, ``qty``) is ``read_only`` in metadata, so the
generic read API must still return them. The write spec used to build its
column list from writable fields only, dropping all three from rows,
``?fields`` selection, filters and sorts.
"""

from __future__ import annotations

from typing import Any

import pytest
from inventory_helpers import api_request, app_for

pytestmark = pytest.mark.db

ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
ENTRY = "inventory.StockEntry"
BIN = "inventory.Bin"


async def _seed(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _post_balanced_stock(admin_app: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    item = await _seed(admin_app, ITEM, {"item_code": "BIN-1", "item_name": "Binned"})
    warehouse = await _seed(admin_app, WAREHOUSE, {"warehouse_name": "Bin store"})
    entry = await _seed(
        admin_app,
        ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-07-01",
            "lines": [{"item": item["id"], "qty": "3", "target_warehouse": warehouse["id"]}],
        },
    )
    submit = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 200, submit.text
    return item, warehouse


async def test_bin_list_includes_warehouse_item_qty(
    inventory_tenants: dict[str, Any],
) -> None:
    """List rows carry the balance dimensions and quantity."""
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item, warehouse = await _post_balanced_stock(admin_app)

    listed = await api_request(admin_app, "GET", f"/api/v1/resource/{BIN}")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == 1, items
    row = items[0]
    assert row["warehouse"] == warehouse["id"], row
    assert row["item"] == item["id"], row
    assert str(row["qty"]) == "3", row


async def test_bin_get_includes_warehouse_item_qty(
    inventory_tenants: dict[str, Any],
) -> None:
    """Single reads carry the same fields as lists."""
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item, warehouse = await _post_balanced_stock(admin_app)

    listed = await api_request(admin_app, "GET", f"/api/v1/resource/{BIN}")
    assert listed.status_code == 200, listed.text
    bin_id = listed.json()["items"][0]["id"]

    got = await api_request(admin_app, "GET", f"/api/v1/resource/{BIN}/{bin_id}")
    assert got.status_code == 200, got.text
    doc = got.json()
    assert doc["warehouse"] == warehouse["id"], doc
    assert doc["item"] == item["id"], doc
    assert str(doc["qty"]) == "3", doc


async def test_bin_field_selection_and_filter(
    inventory_tenants: dict[str, Any],
) -> None:
    """``?fields`` and the filter DSL accept the read-only balance fields."""
    import json as _json

    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item, warehouse = await _post_balanced_stock(admin_app)

    selected = await api_request(
        admin_app,
        "GET",
        f"/api/v1/resource/{BIN}",
        params={"fields": "warehouse,item,qty"},
    )
    assert selected.status_code == 200, selected.text
    row = selected.json()["items"][0]
    assert row["warehouse"] == warehouse["id"], row
    assert row["item"] == item["id"], row
    assert str(row["qty"]) == "3", row

    filters = _json.dumps({"field": "warehouse", "op": "=", "value": warehouse["id"]})
    filtered = await api_request(
        admin_app, "GET", f"/api/v1/resource/{BIN}", params={"filters": filters}
    )
    assert filtered.status_code == 200, filtered.text
    assert len(filtered.json()["items"]) == 1, filtered.json()

    missing = _json.dumps(
        {
            "field": "warehouse",
            "op": "=",
            "value": "00000000-0000-0000-0000-000000000000",
        }
    )
    empty = await api_request(
        admin_app, "GET", f"/api/v1/resource/{BIN}", params={"filters": missing}
    )
    assert empty.status_code == 200, empty.text
    assert empty.json()["items"] == [], empty.json()

    ordered = await api_request(
        admin_app, "GET", f"/api/v1/resource/{BIN}", params={"order_by": "warehouse"}
    )
    assert ordered.status_code == 200, ordered.text
    assert len(ordered.json()["items"]) == 1, ordered.json()


async def test_bin_read_respects_grants(
    inventory_tenants: dict[str, Any],
) -> None:
    """Stock roles read balances; callers without a grant are refused."""
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    stock_app = app_for(inventory_tenants["users"]["stock_user"], ("Stock User",))
    visitor_app = app_for(inventory_tenants["users"]["visitor"], ("Visitor",))
    item, warehouse = await _post_balanced_stock(admin_app)

    listed = await api_request(stock_app, "GET", f"/api/v1/resource/{BIN}")
    assert listed.status_code == 200, listed.text
    row = listed.json()["items"][0]
    assert row["warehouse"] == warehouse["id"], row
    assert row["item"] == item["id"], row
    assert str(row["qty"]) == "3", row

    refused = await api_request(visitor_app, "GET", f"/api/v1/resource/{BIN}")
    assert refused.status_code == 403, refused.text
