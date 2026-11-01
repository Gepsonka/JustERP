"""UOM feature-degradation tests (issue #50, ARCHITECTURE.md §9.12).

Item UOM stays a plain code: with ``masterdata.uom`` available the
submit path validates the code against the tenant's units, without it
the check skips and anything posts. The module is tested both ways, as
the feature contract requires.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from inventory_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ENTRY = "inventory.StockEntry"


async def _enable_masterdata(tenant_id: Any) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'masterdata', 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
        )
    finally:
        await admin.close()
    clear_module_enabled_cache()
    invalidate_all_cached()
    invalidate_feature_cache()


async def _receipt(app: Any, item_id: str, warehouse_id: str) -> Any:
    entry = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}",
            json={
                "entry_type": "Receipt",
                "posting_date": "2026-08-01",
                "lines": [{"item": item_id, "qty": "2", "target_warehouse": warehouse_id}],
            },
        )
    ).json()
    return await api_request(
        app, "POST", f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit", json={"version": 1}
    )


async def test_unknown_uom_posts_without_masterdata(
    inventory_tenants: dict[str, Any],
) -> None:
    """No provider, no check: the plain code is accepted (§9.12 fallback)."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Item",
            json={"item_code": "UOM-1", "item_name": "No masterdata", "uom": "BOGUS"},
        )
    ).json()
    warehouse = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Warehouse",
            json={"warehouse_name": "UOM store"},
        )
    ).json()

    assert (await _receipt(app, item["id"], warehouse["id"])).status_code == 200


async def test_uom_validated_when_masterdata_present(
    inventory_tenants: dict[str, Any],
) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    await _enable_masterdata(tenant_id)

    unit = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/masterdata.Uom",
            json={"uom_name": "Piece", "symbol": "PCS", "category": "Count"},
        )
    ).json()
    assert unit["symbol"] == "PCS"
    warehouse = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Warehouse",
            json={"warehouse_name": "UOM store 2"},
        )
    ).json()

    good = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Item",
            json={"item_code": "UOM-2", "item_name": "Known unit", "uom": "PCS"},
        )
    ).json()
    assert (await _receipt(app, good["id"], warehouse["id"])).status_code == 200

    bad = (
        await api_request(
            app,
            "POST",
            "/api/v1/resource/inventory.Item",
            json={"item_code": "UOM-3", "item_name": "Unknown unit", "uom": "BOGUS"},
        )
    ).json()
    refused = await _receipt(app, bad["id"], warehouse["id"])
    assert refused.status_code == 400, refused.text
    assert "BOGUS" in refused.text

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute("DELETE FROM masterdata.uom WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'masterdata'",
            tenant_id,
        )
    finally:
        await admin.close()
    clear_module_enabled_cache()
    invalidate_all_cached()
    invalidate_feature_cache()
