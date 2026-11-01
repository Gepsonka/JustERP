"""Concurrent posting test (issue #50).

Two parallel submits debiting one bin where only one can succeed: the
per-dimension advisory lock serializes the postings, so exactly one
wins and the Bin still equals the ledger sum.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from inventory_helpers import api_request, app_for

pytestmark = pytest.mark.db

ENTRY = "inventory.StockEntry"


async def test_concurrent_issues_on_one_bin(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Item",
            json={"item_code": "CC-1", "item_name": "Contended"},
        )
    ).json()
    warehouse = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Warehouse",
            json={"warehouse_name": "Contended store"},
        )
    ).json()
    receipt = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}",
            json={
                "entry_type": "Receipt",
                "posting_date": "2026-05-01",
                "lines": [{"item": item["id"], "qty": "10", "target_warehouse": warehouse["id"]}],
            },
        )
    ).json()
    assert (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}/{receipt['id']}/actions/submit",
            json={"version": 1},
        )
    ).status_code == 200

    async def issue() -> int:
        created = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}",
            json={
                "entry_type": "Issue",
                "posting_date": "2026-05-02",
                "lines": [{"item": item["id"], "qty": "7", "source_warehouse": warehouse["id"]}],
            },
        )
        assert created.status_code == 201, created.text
        submitted = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}/{created.json()['id']}/actions/submit",
            json={"version": 1},
        )
        return submitted.status_code

    first, second = await asyncio.gather(issue(), issue())

    assert sorted((first, second)) == [200, 400]
    balance = await api_request(
        app, "GET", f"/api/v1/inventory/stock?item={item['id']}&warehouse={warehouse['id']}"
    )
    assert balance.json()["qty"] == "3"

    import asyncpg

    from inventory_helpers import ADMIN_DSN

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        total = await admin.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry"
            " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3",
            tenant_id,
            UUID(warehouse["id"]),
            UUID(item["id"]),
        )
        assert Decimal(str(total)) == Decimal("3")
    finally:
        await admin.close()
