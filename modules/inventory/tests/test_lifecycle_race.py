"""Lifecycle race tests (issue #274, round 6).

The row lock in the transition paths serializes concurrent writers and the
locked version check rejects losers: without it, concurrent transitions on
one document all succeed. Looped to prove none of this is flaky. The
stale-version race between load and lock is an engine test
(``apps/api/tests/test_lifecycle.py``): it patches engine internals, which
module tests never import (issue #347).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from inventory_helpers import api_request, app_for

pytestmark = pytest.mark.db

ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
ENTRY = "inventory.StockEntry"


async def _seed_posted_entry(app: Any, tag: str) -> tuple[dict[str, Any], dict[str, Any]]:
    item_response = await api_request(
        app, "POST", f"/api/v1/resource/{ITEM}", json={"item_code": f"{tag}", "item_name": tag}
    )
    assert item_response.status_code == 201, item_response.text
    warehouse_response = await api_request(
        app, "POST", f"/api/v1/resource/{WAREHOUSE}", json={"warehouse_name": f"{tag} store"}
    )
    assert warehouse_response.status_code == 201, warehouse_response.text
    item, warehouse = item_response.json(), warehouse_response.json()
    entry_response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}",
        json={
            "entry_type": "Receipt",
            "posting_date": "2026-07-01",
            "lines": [{"item": item["id"], "qty": "3", "target_warehouse": warehouse["id"]}],
        },
    )
    assert entry_response.status_code == 201, entry_response.text
    entry = entry_response.json()
    submitted = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
        json={"version": entry["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    return submitted.json(), {"item": item, "warehouse": warehouse}


async def test_concurrent_cancel_single_winner(inventory_tenants: dict[str, Any]) -> None:
    """Six simultaneous cancels: one 200, the rest 409/400, one reversal."""
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    for loop in range(10):
        submitted, _ = await _seed_posted_entry(admin_app, f"RACE-{loop}")
        results = await asyncio.gather(
            *(
                api_request(
                    admin_app,
                    "POST",
                    f"/api/v1/resource/{ENTRY}/{submitted['id']}/actions/cancel",
                    json={"version": submitted["version"]},
                )
                for _ in range(6)
            )
        )
        codes = sorted(response.status_code for response in results)
        assert codes[0] == 200, codes
        assert all(code in (400, 409) for code in codes[1:]), codes
        final = await api_request(admin_app, "GET", f"/api/v1/resource/{ENTRY}/{submitted['id']}")
        assert final.json()["docstatus"] == 2, final.text
        assert final.json()["version"] == submitted["version"] + 1, final.text
