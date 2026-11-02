"""Stock entry PATCH regression tests (issue #277).

``PATCH`` on a date-bearing inventory document rewrites every physical
column from the merged document; without the shared write coercion the
unchanged ``posting_date`` reached asyncpg as an ISO string (500
``toordinal``). A malformed date is a 400 naming the field instead.
"""

from __future__ import annotations

from typing import Any

import pytest
from inventory_helpers import api_request, app_for

pytestmark = pytest.mark.db

ENTRY = "inventory.StockEntry"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _action(app: Any, entry_id: str, action: str, version: int) -> dict[str, Any]:
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry_id}/actions/{action}",
        json={"version": version},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_stock_entry_patch_date_field(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    created = await _create(
        app,
        ENTRY,
        {"entry_type": "Receipt", "posting_date": "2026-03-01", "lines": []},
    )

    dated = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTRY}/{created['id']}",
        json={"version": created["version"], "posting_date": "2026-04-15"},
    )
    assert dated.status_code == 200, dated.text
    assert dated.json()["posting_date"] == "2026-04-15"

    remarked = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTRY}/{created['id']}",
        json={"version": dated.json()["version"], "remarks": "recount"},
    )
    assert remarked.status_code == 200, remarked.text
    assert remarked.json()["remarks"] == "recount"
    assert remarked.json()["posting_date"] == "2026-04-15"

    malformed = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTRY}/{created['id']}",
        json={"version": remarked.json()["version"], "posting_date": "not-a-date"},
    )
    assert malformed.status_code == 400, malformed.text
    assert any(error["field"] == "posting_date" for error in malformed.json()["errors"]), (
        malformed.text
    )


async def test_amend_copies_date_field(inventory_tenants: dict[str, Any]) -> None:
    """Amend copies the cancelled document through the write model (issue #277)."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = await _create(app, ITEM, {"item_code": "A-001", "item_name": "Amend item"})
    warehouse = await _create(app, WAREHOUSE, {"warehouse_name": "A-Store"})
    created = await _create(
        app,
        ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": item["id"], "qty": "5", "target_warehouse": warehouse["id"]}],
        },
    )
    submitted = await _action(app, created["id"], "submit", created["version"])
    cancelled = await _action(app, created["id"], "cancel", submitted["version"])
    amended = await _action(app, created["id"], "amend", cancelled["version"])
    assert amended["posting_date"] == "2026-03-01"
    assert amended["docstatus"] == 0

    redated = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTRY}/{amended['id']}",
        json={"version": amended["version"], "posting_date": "2026-04-15"},
    )
    assert redated.status_code == 200, redated.text
    assert redated.json()["posting_date"] == "2026-04-15"

    # The amended draft carries typed columns: an unrelated PATCH must
    # not trip over the copied ``posting_date`` (issue #277).
    remarked = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTRY}/{amended['id']}",
        json={"version": redated.json()["version"], "remarks": "amended"},
    )
    assert remarked.status_code == 200, remarked.text
    assert remarked.json()["posting_date"] == "2026-04-15"

    # Encoding limits apply on amended drafts too: NUL bytes are a 400
    # naming the field on every baseline (issue #277, round 3).
    nulled = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTRY}/{amended['id']}",
        json={"version": remarked.json()["version"], "remarks": "a\x00b"},
    )
    assert nulled.status_code == 400, nulled.text
    assert any(error["field"] == "remarks" for error in nulled.json()["errors"]), nulled.text
