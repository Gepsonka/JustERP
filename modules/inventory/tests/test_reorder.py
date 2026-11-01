"""Reorder check tests (issue #50).

The scheduled job finds bins below their item's reorder level and emits
``inventory.stock.below_reorder`` through the outbox — once per
(item, warehouse) breach until the balance recovers above the level.
Re-runs stay quiet, recovery re-arms, and disabled masters or missing
levels never emit.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_inventory.jobs import REORDER_EVENT, reorder_check
from inventory_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ENTRY = "inventory.StockEntry"


async def _ctx(tenant_id: Any) -> Any:
    admin = await asyncpg.connect(ADMIN_DSN)
    return SimpleNamespace(connection=admin, tenant_id=tenant_id)


async def _outbox(admin: asyncpg.Connection, tenant_id: UUID) -> list[Any]:
    return await admin.fetch(
        "SELECT event_type, entity_key, document_id, payload"
        " FROM events.outbox WHERE tenant_id = $1 AND event_type = $2 ORDER BY created_at",
        tenant_id,
        REORDER_EVENT,
    )


async def _receipt(app: Any, item_id: str, warehouse_id: str, qty: str) -> None:
    entry = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}",
            json={
                "entry_type": "Receipt",
                "posting_date": "2026-06-01",
                "lines": [{"item": item_id, "qty": qty, "target_warehouse": warehouse_id}],
            },
        )
    ).json()
    submitted = await api_request(
        app, "POST", f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit", json={"version": 1}
    )
    assert submitted.status_code == 200, submitted.text


async def _issue(app: Any, item_id: str, warehouse_id: str, qty: str) -> int:
    entry = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}",
            json={
                "entry_type": "Issue",
                "posting_date": "2026-06-02",
                "lines": [{"item": item_id, "qty": qty, "source_warehouse": warehouse_id}],
            },
        )
    ).json()
    submitted = await api_request(
        app, "POST", f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit", json={"version": 1}
    )
    return submitted.status_code


async def test_reorder_emits_once_until_recovery(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    item = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Item",
            json={"item_code": "RO-1", "item_name": "Reorder", "reorder_level": "10"},
        )
    ).json()
    warehouse = (
        await api_request(
            app, "POST", "/api/v1/resource/inventory.Warehouse", json={"warehouse_name": "RO-Store"}
        )
    ).json()
    await _receipt(app, item["id"], warehouse["id"], "8")

    ctx = await _ctx(tenant_id)
    try:
        first = await reorder_check(ctx)
        assert first == {"emitted": 1, "rearmed": 0}
        events = await _outbox(ctx.connection, tenant_id)
        assert len(events) == 1
        assert events[0]["entity_key"] == "inventory.Bin"
        assert UUID(str(events[0]["document_id"])) is not None
        payload = events[0]["payload"]
        if isinstance(payload, str):
            import json as _json

            payload = _json.loads(payload)
        assert payload["item"] == item["id"]
        assert payload["warehouse"] == warehouse["id"]
        assert payload["qty"] == "8"
        assert payload["reorder_level"] == "10"

        # Still below: re-running stays quiet.
        assert await reorder_check(ctx) == {"emitted": 0, "rearmed": 0}
        assert len(await _outbox(ctx.connection, tenant_id)) == 1

        # A deeper issue is still the same breach: no second event.
        await _issue(app, item["id"], warehouse["id"], "3")
        assert await reorder_check(ctx) == {"emitted": 0, "rearmed": 0}
        assert len(await _outbox(ctx.connection, tenant_id)) == 1

        # Recovery re-arms without emitting; the next breach emits again.
        await _receipt(app, item["id"], warehouse["id"], "10")
        assert await reorder_check(ctx) == {"emitted": 0, "rearmed": 1}
        assert len(await _outbox(ctx.connection, tenant_id)) == 1
        await _issue(app, item["id"], warehouse["id"], "6")
        assert await reorder_check(ctx) == {"emitted": 1, "rearmed": 0}
        assert len(await _outbox(ctx.connection, tenant_id)) == 2
    finally:
        await ctx.connection.close()


async def test_reorder_skips_levels_and_disabled(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]

    async def stocked(code: str, **item_fields: Any) -> tuple[str, str]:
        item = (
            await api_request(
                app,
                "POST",
                "/api/v1/resource/inventory.Item",
                json={"item_code": code, "item_name": code, **item_fields},
            )
        ).json()
        warehouse = (
            await api_request(
                app,
                "POST",
                "/api/v1/resource/inventory.Warehouse",
                json={"warehouse_name": f"WH-{code}"},
            )
        ).json()
        await _receipt(app, item["id"], warehouse["id"], "1")
        return item["id"], warehouse["id"]

    await stocked("RO-NONE")  # no reorder level

    # Disabled after the breach: the low bin stays, but never emits.
    low_item = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Item",
            json={"item_code": "RO-DIS", "item_name": "RO-DIS", "reorder_level": "5"},
        )
    ).json()
    low_warehouse = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Warehouse",
            json={"warehouse_name": "WH-RO-DIS"},
        )
    ).json()
    await _receipt(app, low_item["id"], low_warehouse["id"], "1")
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/inventory.Item/{low_item['id']}",
        json={"version": low_item["version"], "disabled": True},
    )
    assert patched.status_code == 200, patched.text

    ctx = await _ctx(tenant_id)
    try:
        assert await reorder_check(ctx) == {"emitted": 0, "rearmed": 0}
        assert await _outbox(ctx.connection, tenant_id) == []
    finally:
        await ctx.connection.close()
