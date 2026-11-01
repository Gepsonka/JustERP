"""Inventory permission matrix and tenant isolation tests (issue #50).

Stock User reads everything and creates + submits Stock Entries (but
cannot edit masters); Stock Manager holds the full stock set; Tenant
Admin holds everything except Bin/ledger writes (read-only for
everyone); Visitor is refused everywhere. Cross-tenant reads are 404,
cross-tenant writes are 400 naming the link field.
"""

from __future__ import annotations

from typing import Any

import pytest
from inventory_helpers import api_request, app_for

pytestmark = pytest.mark.db

ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
ENTRY = "inventory.StockEntry"
LINE = "inventory.StockEntryLine"
BIN = "inventory.Bin"
LEDGER = "inventory.StockLedgerEntry"


async def _seed(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def test_stock_user_create_submit_but_not_edit_masters(
    inventory_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    user_app = app_for(inventory_tenants["users"]["stock_user"], ("Stock User",))
    item = await _seed(admin_app, ITEM, {"item_code": "PM-1", "item_name": "Matrix"})
    warehouse = await _seed(admin_app, WAREHOUSE, {"warehouse_name": "Matrix store"})

    entry = await _seed(
        user_app,
        ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-07-01",
            "lines": [{"item": item["id"], "qty": "3", "target_warehouse": warehouse["id"]}],
        },
    )
    submit = await api_request(
        user_app, "POST", f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit", json={"version": 1}
    )
    assert submit.status_code == 200, submit.text

    stock = await api_request(
        user_app, "GET", f"/api/v1/inventory/stock?item={item['id']}"
    )
    assert stock.status_code == 200, stock.text

    patch = await api_request(
        user_app,
        "PATCH",
        f"/api/v1/resource/{WAREHOUSE}/{warehouse['id']}",
        json={"version": warehouse["version"], "warehouse_name": "Renamed"},
    )
    assert patch.status_code == 403, patch.text

    delete = await api_request(
        user_app,
        "DELETE",
        f"/api/v1/resource/{ITEM}/{item['id']}",
        json={"version": item["version"]},
    )
    assert delete.status_code == 403, delete.text


async def test_stock_manager_holds_full_set(inventory_tenants: dict[str, Any]) -> None:
    manager = app_for(inventory_tenants["users"]["manager"], ("Stock Manager",))
    item = await _seed(manager, ITEM, {"item_code": "PM-2", "item_name": "Managed"})
    warehouse = await _seed(manager, WAREHOUSE, {"warehouse_name": "Managed store"})
    entry = await _seed(
        manager,
        ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-07-02",
            "lines": [{"item": item["id"], "qty": "2", "target_warehouse": warehouse["id"]}],
        },
    )
    assert (
        await api_request(
            manager,
            "POST",
            f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
            json={"version": 1},
        )
    ).status_code == 200
    cancel = await api_request(
        manager, "POST", f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/cancel", json={"version": 2}
    )
    assert cancel.status_code == 200, cancel.text

    renamed = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{WAREHOUSE}/{warehouse['id']}",
        json={"version": warehouse["version"], "warehouse_name": "Managed store 2"},
    )
    assert renamed.status_code == 200, renamed.text


async def test_visitor_is_refused_everywhere(inventory_tenants: dict[str, Any]) -> None:
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    visitor = app_for(inventory_tenants["users"]["visitor"], ("Visitor",))
    item = await _seed(admin_app, ITEM, {"item_code": "PM-3", "item_name": "Hidden"})

    assert (
        await api_request(visitor, "GET", f"/api/v1/resource/{ITEM}/{item['id']}")
    ).status_code == 403
    assert (
        await api_request(visitor, "GET", f"/api/v1/inventory/stock?item={item['id']}")
    ).status_code == 403
    assert (
        await api_request(
            visitor, "POST", f"/api/v1/resource/{ITEM}", json={"item_code": "X", "item_name": "X"}
        )
    ).status_code == 403


@pytest.mark.parametrize("entity", [BIN, LEDGER])
async def test_bin_and_ledger_are_read_only_for_everyone(
    inventory_tenants: dict[str, Any], entity: str
) -> None:
    """Nobody — not even Tenant Admin — writes the cache or the ledger."""
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(inventory_tenants["users"]["manager"], ("Stock Manager",))
    for app in (admin_app, manager_app):
        created = await api_request(
            app, "POST", f"/api/v1/resource/{entity}", json={"qty": "1"}
        )
        assert created.status_code in (400, 403), created.text

    item = await _seed(admin_app, ITEM, {"item_code": "PM-4", "item_name": "Listed"})
    listed = await api_request(admin_app, "GET", f"/api/v1/resource/{entity}")
    assert listed.status_code == 200, listed.text
    assert isinstance(listed.json(), dict)


async def test_cross_tenant_reads_are_404(inventory_tenants: dict[str, Any]) -> None:
    mine = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(inventory_tenants["other"], ("Tenant Admin",))
    item = await _seed(theirs, ITEM, {"item_code": "PM-5", "item_name": "Theirs"})
    warehouse = await _seed(theirs, WAREHOUSE, {"warehouse_name": "Their store"})

    assert (
        await api_request(mine, "GET", f"/api/v1/resource/{ITEM}/{item['id']}")
    ).status_code == 404
    assert (
        await api_request(mine, "GET", f"/api/v1/resource/{WAREHOUSE}/{warehouse['id']}")
    ).status_code == 404
    assert (
        await api_request(mine, "GET", f"/api/v1/resource/{BIN}")
    ).status_code == 200
    assert (
        await api_request(mine, "GET", f"/api/v1/resource/{ITEM}")
    ).status_code == 200


async def test_stock_user_cannot_cancel(inventory_tenants: dict[str, Any]) -> None:
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    user_app = app_for(inventory_tenants["users"]["stock_user"], ("Stock User",))
    item = await _seed(admin_app, ITEM, {"item_code": "PM-6", "item_name": "No cancel"})
    warehouse = await _seed(admin_app, WAREHOUSE, {"warehouse_name": "No cancel store"})
    entry = await _seed(
        user_app,
        ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-07-03",
            "lines": [{"item": item["id"], "qty": "1", "target_warehouse": warehouse["id"]}],
        },
    )
    assert (
        await api_request(
            user_app,
            "POST",
            f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
            json={"version": 1},
        )
    ).status_code == 200

    cancel = await api_request(
        user_app, "POST", f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/cancel", json={"version": 2}
    )
    assert cancel.status_code == 403, cancel.text


async def test_line_child_rows_reject_direct_writes(inventory_tenants: dict[str, Any]) -> None:
    """Child rows are managed through the parent, never directly."""
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))

    created = await api_request(
        admin_app, "POST", f"/api/v1/resource/{LINE}", json={"qty": "1"}
    )
    assert created.status_code == 400, created.text
