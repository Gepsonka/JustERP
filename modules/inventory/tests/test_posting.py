"""Stock posting and reversal tests (issue #50, ARCHITECTURE.md §20).

End-to-end coverage of the submit/cancel pipeline through the real API:
receipts post +qty, issues -qty, transfers move atomically, negative
postings are refused with nothing left behind, cancelling appends
reversals (idempotent), and cancelling twice fails. Every assertion
reads the ledger and the Bin back from the database.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from inventory_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
ENTRY = "inventory.StockEntry"
LEDGER = "inventory.StockLedgerEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_item(app: Any, code: str, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"item_code": code, "item_name": f"Item {code}"}
    values.update(overrides)
    return await _create(app, ITEM, values)


async def _seed_warehouse(app: Any, name: str, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"warehouse_name": name}
    values.update(overrides)
    return await _create(app, WAREHOUSE, values)


async def _seed_entry(
    app: Any, entry_type: str, lines: list[dict[str, Any]], **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "entry_type": entry_type,
        "posting_date": "2026-02-01",
        "lines": lines,
    }
    values.update(overrides)
    return await _create(app, ENTRY, values)


async def _submit(app: Any, entry_id: str, version: int = 1) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry_id}/actions/submit",
        json={"version": version},
    )


async def _cancel(app: Any, entry_id: str, version: int) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry_id}/actions/cancel",
        json={"version": version},
    )


async def _ledger_rows(tenant_id: UUID, entry_id: str | None = None) -> list[Any]:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        if entry_id is None:
            rows = await admin.fetch(
                "SELECT warehouse, item, qty, is_reversal, source_id"
                " FROM inventory.stock_ledger_entry WHERE tenant_id = $1",
                tenant_id,
            )
        else:
            rows = await admin.fetch(
                "SELECT warehouse, item, qty, is_reversal FROM inventory.stock_ledger_entry"
                " WHERE tenant_id = $1 AND source_id = $2",
                tenant_id,
                UUID(entry_id),
            )
        return [dict(row) for row in rows]
    finally:
        await admin.close()


async def _bin_qty(tenant_id: UUID, warehouse_id: str, item_id: str) -> Decimal:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        total = await admin.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
            " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3",
            tenant_id,
            UUID(warehouse_id),
            UUID(item_id),
        )
        return Decimal(str(total))
    finally:
        await admin.close()


async def test_receipt_posts_plus_qty_and_cancel_reverses(
    inventory_tenants: dict[str, Any],
) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = await _seed_item(app, "R-001")
    warehouse = await _seed_warehouse(app, "R-Store")
    entry = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "5", "target_warehouse": warehouse["id"]}]
    )

    response = await _submit(app, entry["id"])

    assert response.status_code == 200, response.text
    assert response.json()["docstatus"] == 1
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal("5")
    rows = await _ledger_rows(tenant_id, entry["id"])
    assert len(rows) == 1
    assert rows[0]["qty"] == Decimal("5")
    assert rows[0]["is_reversal"] is False

    cancel = await _cancel(app, entry["id"], version=2)
    assert cancel.status_code == 200, cancel.text
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal("0")
    rows = await _ledger_rows(tenant_id, entry["id"])
    assert len(rows) == 2
    assert sorted(row["qty"] for row in rows) == [Decimal("-5"), Decimal("5")]
    assert sum(1 for row in rows if row["is_reversal"]) == 1


async def test_issue_posts_minus_qty(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = await _seed_item(app, "I-001")
    warehouse = await _seed_warehouse(app, "I-Store")
    receipt = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "10", "target_warehouse": warehouse["id"]}]
    )
    assert (await _submit(app, receipt["id"])).status_code == 200
    issue = await _seed_entry(
        app, "Issue", [{"item": item["id"], "qty": "4", "source_warehouse": warehouse["id"]}]
    )

    response = await _submit(app, issue["id"])

    assert response.status_code == 200, response.text
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal("6")
    rows = await _ledger_rows(tenant_id, issue["id"])
    assert len(rows) == 1
    assert rows[0]["qty"] == Decimal("-4")


async def test_transfer_moves_atomically(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = await _seed_item(app, "T-001")
    source = await _seed_warehouse(app, "T-Source")
    target = await _seed_warehouse(app, "T-Target")
    receipt = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "8", "target_warehouse": source["id"]}]
    )
    assert (await _submit(app, receipt["id"])).status_code == 200
    transfer = await _seed_entry(
        app,
        "Transfer",
        [
            {
                "item": item["id"],
                "qty": "3",
                "source_warehouse": source["id"],
                "target_warehouse": target["id"],
            }
        ],
    )

    response = await _submit(app, transfer["id"])

    assert response.status_code == 200, response.text
    assert await _bin_qty(tenant_id, source["id"], item["id"]) == Decimal("5")
    assert await _bin_qty(tenant_id, target["id"], item["id"]) == Decimal("3")
    rows = await _ledger_rows(tenant_id, transfer["id"])
    assert sorted(row["qty"] for row in rows) == [Decimal("-3"), Decimal("3")]


async def test_negative_posting_refused_with_no_trace(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = await _seed_item(app, "N-001")
    warehouse = await _seed_warehouse(app, "N-Store")
    issue = await _seed_entry(
        app, "Issue", [{"item": item["id"], "qty": "4", "source_warehouse": warehouse["id"]}]
    )

    response = await _submit(app, issue["id"])

    assert response.status_code == 400, response.text
    assert "negative" in response.text.lower() or "go negative" in response.text
    assert await _ledger_rows(tenant_id, issue["id"]) == []
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal("0")
    reread = await api_request(app, "GET", f"/api/v1/resource/{ENTRY}/{issue['id']}")
    assert reread.json()["docstatus"] == 0


async def test_transfer_refused_when_target_leg_would_go_negative(
    inventory_tenants: dict[str, Any],
) -> None:
    """One post_entries call carries both legs: either both land or neither."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = await _seed_item(app, "A-001")
    source = await _seed_warehouse(app, "A-Source")
    target = await _seed_warehouse(app, "A-Target")
    receipt = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "2", "target_warehouse": target["id"]}]
    )
    assert (await _submit(app, receipt["id"])).status_code == 200
    # Siphon the target empty through a valid issue so the transfer's
    # -qty leg on the target-side... (transfer only debits the source).
    transfer = await _seed_entry(
        app,
        "Transfer",
        [
            {
                "item": item["id"],
                "qty": "5",
                "source_warehouse": target["id"],
                "target_warehouse": source["id"],
            }
        ],
    )

    response = await _submit(app, transfer["id"])

    assert response.status_code == 400, response.text
    assert await _ledger_rows(tenant_id, transfer["id"]) == []
    assert await _bin_qty(tenant_id, target["id"], item["id"]) == Decimal("2")
    assert await _bin_qty(tenant_id, source["id"], item["id"]) == Decimal("0")


async def test_cancel_twice_fails(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = await _seed_item(app, "C-001")
    warehouse = await _seed_warehouse(app, "C-Store")
    entry = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "1", "target_warehouse": warehouse["id"]}]
    )
    assert (await _submit(app, entry["id"])).status_code == 200
    assert (await _cancel(app, entry["id"], version=2)).status_code == 200

    second = await _cancel(app, entry["id"], version=3)

    assert second.status_code == 400, second.text


async def test_submit_twice_fails(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = await _seed_item(app, "S-001")
    warehouse = await _seed_warehouse(app, "S-Store")
    entry = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "1", "target_warehouse": warehouse["id"]}]
    )
    assert (await _submit(app, entry["id"])).status_code == 200

    second = await _submit(app, entry["id"], version=2)

    assert second.status_code == 400, second.text


async def test_cancel_refused_when_reversal_would_go_negative(
    inventory_tenants: dict[str, Any],
) -> None:
    """Cancelling a receipt after its stock left must fail, not corrupt."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = await _seed_item(app, "G-001")
    warehouse = await _seed_warehouse(app, "G-Store")
    receipt = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "6", "target_warehouse": warehouse["id"]}]
    )
    assert (await _submit(app, receipt["id"])).status_code == 200
    issue = await _seed_entry(
        app, "Issue", [{"item": item["id"], "qty": "6", "source_warehouse": warehouse["id"]}]
    )
    assert (await _submit(app, issue["id"])).status_code == 200

    response = await _cancel(app, receipt["id"], version=2)

    assert response.status_code == 400, response.text
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal("0")


@pytest.mark.parametrize(
    ("entry_type", "line"),
    [
        ("Receipt", {"source": True, "target": False}),
        ("Issue", {"source": False, "target": True}),
        ("Transfer", {"source": True, "target": False}),
        ("Transfer", {"source": False, "target": True}),
    ],
)
async def test_entry_type_warehouse_rules(
    inventory_tenants: dict[str, Any], entry_type: str, line: dict[str, bool]
) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = await _seed_item(app, f"V-{entry_type[:2]}-{line['source']}-{line['target']}")
    warehouse = await _seed_warehouse(app, f"V-{entry_type[:2]}-{line['source']}")
    other = await _seed_warehouse(app, f"V-{entry_type[:2]}-other-{line['target']}")
    row: dict[str, Any] = {"item": item["id"], "qty": "1"}
    if line["source"]:
        row["source_warehouse"] = warehouse["id"]
    if line["target"]:
        row["target_warehouse"] = other["id"]
    entry = await _seed_entry(app, entry_type, [row])

    response = await _submit(app, entry["id"])

    assert response.status_code == 400, response.text


async def test_transfer_same_warehouse_refused(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = await _seed_item(app, "W-001")
    warehouse = await _seed_warehouse(app, "W-Store")
    entry = await _seed_entry(
        app,
        "Transfer",
        [
            {
                "item": item["id"],
                "qty": "1",
                "source_warehouse": warehouse["id"],
                "target_warehouse": warehouse["id"],
            }
        ],
    )

    response = await _submit(app, entry["id"])

    assert response.status_code == 400, response.text


async def test_submit_without_lines_refused(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    entry = await _create(
        app, ENTRY, {"entry_type": "Receipt", "posting_date": "2026-02-01", "lines": []}
    )

    response = await _submit(app, entry["id"])

    assert response.status_code == 400, response.text


async def test_non_stock_item_refused(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = await _seed_item(app, "SRV-1", is_stock_item=False)
    warehouse = await _seed_warehouse(app, "SRV-Store")
    entry = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "2", "target_warehouse": warehouse["id"]}]
    )

    response = await _submit(app, entry["id"])

    assert response.status_code == 400, response.text
    assert "stock item" in response.text


async def test_disabled_masters_refused(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = await _seed_item(app, "D-001", disabled=True)
    warehouse = await _seed_warehouse(app, "D-Store")
    entry = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "2", "target_warehouse": warehouse["id"]}]
    )

    assert (await _submit(app, entry["id"])).status_code == 400

    item2 = await _seed_item(app, "D-002")
    dead_store = await _seed_warehouse(app, "D-Dead", disabled=True)
    entry2 = await _seed_entry(
        app, "Receipt", [{"item": item2["id"], "qty": "2", "target_warehouse": dead_store["id"]}]
    )
    assert (await _submit(app, entry2["id"])).status_code == 400


async def test_deleted_item_refused_at_submit(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = await _seed_item(app, "X-001")
    warehouse = await _seed_warehouse(app, "X-Store")
    entry = await _seed_entry(
        app, "Receipt", [{"item": item["id"], "qty": "2", "target_warehouse": warehouse["id"]}]
    )
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE inventory.item SET deleted_at = now() WHERE id = $1 AND tenant_id = $2",
            UUID(item["id"]),
            tenant_id,
        )
    finally:
        await admin.close()

    response = await _submit(app, entry["id"])

    assert response.status_code == 400, response.text


async def test_warehouse_tree_cycles_refused(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    parent = await _seed_warehouse(app, "Cycle-Parent")
    child = await _seed_warehouse(app, "Cycle-Child", parent_warehouse=parent["id"])

    loop = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{WAREHOUSE}/{parent['id']}",
        json={"version": parent["version"], "parent_warehouse": child["id"]},
    )
    assert loop.status_code == 400, loop.text

    selfish = await _seed_warehouse(app, "Cycle-Self")
    same = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{WAREHOUSE}/{selfish['id']}",
        json={"version": selfish["version"], "parent_warehouse": selfish["id"]},
    )
    assert same.status_code == 400, same.text
