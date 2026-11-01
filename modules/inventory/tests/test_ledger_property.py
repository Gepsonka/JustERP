"""Stock ledger property tests (issue #50 acceptance, ARCHITECTURE.md §20).

``Bin always equals the ledger sum``: randomized sequences of receipts,
issues, transfers and cancellations across several items and warehouses
run through the real API, and after every step the test asserts the Bin
cache equals the ledger sum per (warehouse, item), no Bin is negative, a
refused posting leaves no trace, and ``rebuild_balances`` reproduces the
cache exactly — and repairs a corrupted one.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.ledger import rebuild_balances
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from inventory_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ENTRY = "inventory.StockEntry"

# One example drives a few items, warehouses and actions; shrinking keeps
# failing sequences minimal while 200 examples cover the interleavings.
ACTIONS = st.lists(
    st.tuples(
        st.sampled_from(["receipt", "issue", "transfer", "cancel"]),
        st.integers(min_value=0, max_value=2),
        st.integers(min_value=0, max_value=1),
        st.integers(min_value=1, max_value=9),
    ),
    min_size=1,
    max_size=25,
)


def _tracked() -> dict[tuple[int, int], Decimal]:
    return defaultdict(lambda: Decimal("0"))


async def _expected(admin: asyncpg.Connection, tenant_id: UUID) -> dict[tuple[UUID, UUID], Decimal]:
    """Ledger sums per (warehouse, item) straight from the entries."""
    rows = await admin.fetch(
        "SELECT warehouse, item, COALESCE(SUM(qty), 0) AS total"
        " FROM inventory.stock_ledger_entry WHERE tenant_id = $1"
        " GROUP BY warehouse, item",
        tenant_id,
    )
    return {
        (UUID(str(row["warehouse"])), UUID(str(row["item"]))): Decimal(str(row["total"]))
        for row in rows
    }


async def _cached(admin: asyncpg.Connection, tenant_id: UUID) -> dict[tuple[UUID, UUID], Decimal]:
    """Bin cache per (warehouse, item)."""
    rows = await admin.fetch(
        "SELECT warehouse, item, qty FROM inventory.stock_ledger_entry_balance"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    return {
        (UUID(str(row["warehouse"])), UUID(str(row["item"]))): Decimal(str(row["qty"]))
        for row in rows
    }


@settings(
    max_examples=200,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    deadline=None,
)
@given(actions=ACTIONS)
async def test_bin_always_equals_ledger_sum(
    inventory_tenants: dict[str, Any], actions: list[tuple[str, int, int, int]]
) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    tag = uuid.uuid4().hex[:8]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        items: list[str] = []
        for index in range(3):
            response = await api_request(
                app,
                "POST",
                "/api/v1/resource/inventory.Item",
                json={"item_code": f"P-{tag}-{index}", "item_name": f"Prop {tag} {index}"},
            )
            assert response.status_code == 201, response.text
            items.append(response.json()["id"])
        warehouses: list[str] = []
        for index in range(2):
            response = await api_request(
                app,
                "POST",
                "/api/v1/resource/inventory.Warehouse",
                json={"warehouse_name": f"PropWH {tag} {index}"},
            )
            assert response.status_code == 201, response.text
            warehouses.append(response.json()["id"])

        open_entries: list[str] = []
        submitted: dict[str, list[tuple[str, UUID, UUID, Decimal]]] = {}

        async def check() -> None:
            expected = await _expected(admin, tenant_id)
            cached = await _cached(admin, tenant_id)
            combos = set(expected) | set(cached)
            for combo in combos:
                assert cached.get(combo, Decimal("0")) == expected.get(combo, Decimal("0")), combo
            assert all(qty >= 0 for qty in cached.values())
            report = await rebuild_balances(admin, tenant_id=tenant_id)
            assert report.fixed == 0

        for step, (action, item_idx, wh_idx, qty_raw) in enumerate(actions):
            item = items[item_idx]
            warehouse = warehouses[wh_idx]
            other = warehouses[1 - wh_idx]
            qty = Decimal(qty_raw)
            if action == "cancel":
                candidates = [entry for entry in open_entries if entry in submitted]
                if not candidates:
                    continue
                entry_id = candidates[step % len(candidates)]
                legs = submitted[entry_id]
                before_bins = await _cached(admin, tenant_id)
                before_count = await admin.fetchval(
                    "SELECT COUNT(*) FROM inventory.stock_ledger_entry WHERE tenant_id = $1",
                    tenant_id,
                )
                current = await api_request(app, "GET", f"/api/v1/resource/{ENTRY}/{entry_id}")
                cancel = await api_request(
                    app,
                    "POST",
                    f"/api/v1/resource/{ENTRY}/{entry_id}/actions/cancel",
                    json={"version": current.json()["version"]},
                )
                if cancel.status_code == 200:
                    open_entries.remove(entry_id)
                    # Reversal of a fully-consumed receipt is refused: the
                    # entry stays open and nothing changes.
                    after_bins = await _cached(admin, tenant_id)
                    after_count = await admin.fetchval(
                        "SELECT COUNT(*) FROM inventory.stock_ledger_entry WHERE tenant_id = $1",
                        tenant_id,
                    )
                    if after_count == before_count:
                        assert after_bins == before_bins
                    else:
                        for _, wh, it, _leg_qty in legs:
                            before_bins[(wh, it)] = before_bins.get((wh, it), Decimal("0"))
                    del submitted[entry_id]
                else:
                    assert cancel.status_code == 400, cancel.text
                    assert await _cached(admin, tenant_id) == before_bins
                    assert (
                        await admin.fetchval(
                            "SELECT COUNT(*) FROM inventory.stock_ledger_entry"
                            " WHERE tenant_id = $1",
                            tenant_id,
                        )
                        == before_count
                    )
                await check()
                continue
            if action == "receipt":
                lines = [{"item": item, "qty": str(qty), "target_warehouse": warehouse}]
                legs = [(action, UUID(warehouse), UUID(item), qty)]
            elif action == "issue":
                lines = [{"item": item, "qty": str(qty), "source_warehouse": warehouse}]
                legs = [(action, UUID(warehouse), UUID(item), -qty)]
            else:
                lines = [
                    {
                        "item": item,
                        "qty": str(qty),
                        "source_warehouse": warehouse,
                        "target_warehouse": other,
                    }
                ]
                legs = [
                    (action, UUID(warehouse), UUID(item), -qty),
                    (action, UUID(other), UUID(item), qty),
                ]
            created = await api_request(
                app,
                "POST",
                f"/api/v1/resource/{ENTRY}",
                json={
                    "entry_type": action.capitalize(),
                    "posting_date": "2026-03-01",
                    "lines": lines,
                },
            )
            assert created.status_code == 201, created.text
            entry_id = created.json()["id"]
            before_bins = await _cached(admin, tenant_id)
            before_count = await admin.fetchval(
                "SELECT COUNT(*) FROM inventory.stock_ledger_entry WHERE tenant_id = $1", tenant_id
            )
            posted = await api_request(
                app,
                "POST",
                f"/api/v1/resource/{ENTRY}/{entry_id}/actions/submit",
                json={"version": 1},
            )
            if posted.status_code == 200:
                open_entries.append(entry_id)
                submitted[entry_id] = legs
            else:
                assert posted.status_code == 400, posted.text
                assert await _ledger_rows_for(admin, tenant_id, entry_id) == 0
                assert await _cached(admin, tenant_id) == before_bins
                assert (
                    await admin.fetchval(
                        "SELECT COUNT(*) FROM inventory.stock_ledger_entry WHERE tenant_id = $1",
                        tenant_id,
                    )
                    == before_count
                )
            await check()
    finally:
        await admin.close()


async def _ledger_rows_for(admin: asyncpg.Connection, tenant_id: UUID, entry_id: str) -> int:
    return int(
        await admin.fetchval(
            "SELECT COUNT(*) FROM inventory.stock_ledger_entry"
            " WHERE tenant_id = $1 AND source_id = $2",
            tenant_id,
            UUID(entry_id),
        )
    )


async def test_rebuild_repairs_corrupted_bin(inventory_tenants: dict[str, Any]) -> None:
    """A corrupted Bin row is no worse than drift: rebuild restores it."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Item",
            json={"item_code": "RC-1", "item_name": "Rebuild item"},
        )
    ).json()
    warehouse = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Warehouse",
            json={"warehouse_name": "Rebuild store"},
        )
    ).json()
    entry = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}",
            json={
                "entry_type": "Receipt",
                "posting_date": "2026-03-02",
                "lines": [{"item": item["id"], "qty": "7", "target_warehouse": warehouse["id"]}],
            },
        )
    ).json()
    assert (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
            json={"version": 1},
        )
    ).status_code == 200

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE inventory.stock_ledger_entry_balance SET qty = 999"
            " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3",
            tenant_id,
            UUID(warehouse["id"]),
            UUID(item["id"]),
        )
        corrupted = await _cached(admin, tenant_id)
        assert corrupted[(UUID(warehouse["id"]), UUID(item["id"]))] == Decimal("999")

        report = await rebuild_balances(admin, tenant_id=tenant_id)

        assert report.fixed == 1
        expected = await _expected(admin, tenant_id)
        assert await _cached(admin, tenant_id) == expected
        assert expected[(UUID(warehouse["id"]), UUID(item["id"]))] == Decimal("7")
        # A clean rebuild reports no drift.
        assert (await rebuild_balances(admin, tenant_id=tenant_id)).fixed == 0
    finally:
        await admin.close()
