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


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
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
