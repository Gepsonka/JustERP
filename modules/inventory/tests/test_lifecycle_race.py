"""Lifecycle race tests (issue #274, round 6).

The row lock in the transition paths serializes concurrent writers and the
locked version check rejects losers: without it, concurrent transitions on
one document all succeed. Looped to prove none of this is flaky.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import asyncpg
import erp_api.resource.lifecycle as lifecycle
import pytest
from inventory_helpers import ADMIN_DSN, api_request, app_for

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


async def test_stale_submit_after_concurrent_commit(
    inventory_tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer committing between load and lock still loses with a 409."""
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item_response = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ITEM}",
        json={"item_code": "RACE-S", "item_name": "s"},
    )
    warehouse_response = await api_request(
        admin_app, "POST", f"/api/v1/resource/{WAREHOUSE}", json={"warehouse_name": "race s store"}
    )
    entry_response = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ENTRY}",
        json={
            "entry_type": "Receipt",
            "posting_date": "2026-07-01",
            "lines": [
                {
                    "item": item_response.json()["id"],
                    "qty": "3",
                    "target_warehouse": warehouse_response.json()["id"],
                }
            ],
        },
    )
    entry = entry_response.json()
    version = entry["version"]
    original = lifecycle._load_for_action

    async def racing(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        conn = await asyncpg.connect(ADMIN_DSN)
        try:
            await conn.execute(
                "UPDATE inventory.stock_entry SET posting_date = '2026-01-02' WHERE id = $1",
                UUID(entry["id"]),
            )
        finally:
            await conn.close()
        return result

    monkeypatch.setattr(lifecycle, "_load_for_action", racing)
    response = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
        json={"version": version},
    )
    assert response.status_code == 409, response.text
    assert response.json()["details"]["current_version"] == version + 1
    reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ENTRY}/{entry['id']}")
    assert reread.json()["docstatus"] == 0, reread.text
    assert reread.json()["posting_date"] == "2026-01-02", reread.text
    assert reread.json()["version"] == version + 1, reread.text
