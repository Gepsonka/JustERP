"""Stock route and service tests (issue #50).

``GET /api/v1/inventory/stock`` answers from the Bin through the
``inventory.stock`` service: balances per warehouse, totals across them,
tenant isolation (another tenant's masters read as 404), the permission
gate, and the disabled-module 404. The service itself is covered
directly too, including the unknown-combination zero.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_inventory.service import ITEMS_SERVICE, STOCK_SERVICE, ItemsService, StockService
from inventory_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
ENTRY = "inventory.StockEntry"


async def _seed_stocked_item(app: Any) -> dict[str, str]:
    item = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ITEM}",
            json={"item_code": "STK-1", "item_name": "Stocked"},
        )
    ).json()
    first = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{WAREHOUSE}",
            json={"warehouse_name": "Stock-A"},
        )
    ).json()
    second = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{WAREHOUSE}",
            json={"warehouse_name": "Stock-B"},
        )
    ).json()
    for warehouse_id, qty in ((first["id"], "10"), (second["id"], "4")):
        entry = (
            await api_request(
                app,
                "POST",
                f"/api/v1/resource/{ENTRY}",
                json={
                    "entry_type": "Receipt",
                    "posting_date": "2026-04-01",
                    "lines": [{"item": item["id"], "qty": qty, "target_warehouse": warehouse_id}],
                },
            )
        ).json()
        submitted = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
            json={"version": 1},
        )
        assert submitted.status_code == 200, submitted.text
    return {"item": item["id"], "first": first["id"], "second": second["id"]}


async def test_stock_route_returns_total_and_breakdown(
    inventory_tenants: dict[str, Any],
) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    ids = await _seed_stocked_item(app)

    total = await api_request(app, "GET", f"/api/v1/inventory/stock?item={ids['item']}")

    assert total.status_code == 200, total.text
    body = total.json()
    assert body["item"] == ids["item"]
    assert body["warehouse"] is None
    assert body["qty"] == "14"
    assert {row["warehouse"]: row["qty"] for row in body["balances"]} == {
        ids["first"]: "10",
        ids["second"]: "4",
    }

    single = await api_request(
        app, "GET", f"/api/v1/inventory/stock?item={ids['item']}&warehouse={ids['first']}"
    )
    assert single.status_code == 200, single.text
    assert single.json() == {
        "item": ids["item"],
        "warehouse": ids["first"],
        "qty": "10",
        "balances": [],
    }


async def test_stock_route_mounts_under_module_prefix(
    inventory_tenants: dict[str, Any],
) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    ids = await _seed_stocked_item(app)

    response = await api_request(app, "GET", f"/api/v1/m/inventory/stock?item={ids['item']}")

    assert response.status_code == 200, response.text
    assert response.json()["qty"] == "14"


async def test_stock_route_unknown_bin_reads_zero(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    item = (
        await api_request(
            app,
            "POST",
            f"/api/v1/resource/{ITEM}",
            json={"item_code": "STK-0", "item_name": "Empty"},
        )
    ).json()
    warehouse = (
        await api_request(
            app, "POST", f"/api/v1/resource/{WAREHOUSE}", json={"warehouse_name": "Empty store"}
        )
    ).json()

    response = await api_request(
        app, "GET", f"/api/v1/inventory/stock?item={item['id']}&warehouse={warehouse['id']}"
    )

    assert response.status_code == 200, response.text
    assert response.json()["qty"] == "0"


async def test_stock_route_needs_item(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))

    response = await api_request(app, "GET", "/api/v1/inventory/stock")

    assert response.status_code in (400, 422), response.text


async def test_stock_route_rejects_foreign_masters(inventory_tenants: dict[str, Any]) -> None:
    """Another tenant's item or warehouse reads as 404, never as numbers."""
    mine = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(inventory_tenants["other"], ("Tenant Admin",))
    foreign_item = (
        await api_request(
            theirs,
            "POST",
            f"/api/v1/resource/{ITEM}",
            json={"item_code": "FOR-1", "item_name": "Foreign"},
        )
    ).json()
    foreign_warehouse = (
        await api_request(
            theirs,
            "POST",
            f"/api/v1/resource/{WAREHOUSE}",
            json={"warehouse_name": "Foreign store"},
        )
    ).json()

    assert (
        await api_request(mine, "GET", f"/api/v1/inventory/stock?item={foreign_item['id']}")
    ).status_code == 404

    own = await _seed_stocked_item(mine)
    assert (
        await api_request(
            mine,
            "GET",
            f"/api/v1/inventory/stock?item={own['item']}&warehouse={foreign_warehouse['id']}",
        )
    ).status_code == 404


async def test_stock_route_without_read_grant_is_forbidden(
    inventory_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    ids = await _seed_stocked_item(admin_app)
    visitor = app_for(inventory_tenants["users"]["visitor"], ("Visitor",))

    response = await api_request(visitor, "GET", f"/api/v1/inventory/stock?item={ids['item']}")

    assert response.status_code == 403, response.text


async def test_stock_route_without_module_is_not_found(
    inventory_tenants: dict[str, Any],
) -> None:
    """A tenant without the module gets the bare 404, like any unknown path."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        from inventory_helpers import make_member

        plain = await make_member(admin, "plain", ["Tenant Admin"])
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'core', 'enabled')",
            plain["tenant_id"],
        )
        try:
            app = app_for(plain, ("Tenant Admin",))
            response = await api_request(app, "GET", f"/api/v1/inventory/stock?item={UUID(int=0)}")
            assert response.status_code == 404, response.text
        finally:
            from inventory_helpers import cleanup_tenant

            await cleanup_tenant(admin, plain["tenant_id"], [plain["user_id"]])
    finally:
        await admin.close()


async def test_cross_tenant_line_is_refused(inventory_tenants: dict[str, Any]) -> None:
    """A receipt line pointing at another tenant's warehouse is refused."""
    mine = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(inventory_tenants["other"], ("Tenant Admin",))
    item = (
        await api_request(
            mine,
            "POST",
            f"/api/v1/resource/{ITEM}",
            json={"item_code": "CT-1", "item_name": "Cross tenant"},
        )
    ).json()
    foreign_warehouse = (
        await api_request(
            theirs,
            "POST",
            f"/api/v1/resource/{WAREHOUSE}",
            json={"warehouse_name": "Foreign line store"},
        )
    ).json()

    response = await api_request(
        mine,
        "POST",
        f"/api/v1/resource/{ENTRY}",
        json={
            "entry_type": "Receipt",
            "posting_date": "2026-04-02",
            "lines": [
                {"item": item["id"], "qty": "1", "target_warehouse": foreign_warehouse["id"]}
            ],
        },
    )

    assert response.status_code == 400, response.text


async def test_stock_service_reads_bins(inventory_tenants: dict[str, Any]) -> None:
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    ids = await _seed_stocked_item(app)
    service = StockService()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await service.get_balance(admin, tenant_id, UUID(ids["item"])) == Decimal(14)
        assert await service.get_balance(
            admin, tenant_id, UUID(ids["item"]), UUID(ids["first"])
        ) == Decimal(10)
        assert await service.available(
            admin, tenant_id, UUID(ids["item"]), UUID(ids["second"])
        ) == Decimal(4)
        assert await service.get_balance(admin, tenant_id, UUID(int=1)) == Decimal(0)
    finally:
        await admin.close()


async def test_stock_service_provided_through_registry(
    inventory_tenants: dict[str, Any],
) -> None:
    """The module provides ``inventory.stock`` for other modules (§10.7)."""
    from erp_core.sdk import build_engine_registries

    registries = await build_engine_registries()
    try:
        provided = registries.services.optional(STOCK_SERVICE)
        assert isinstance(provided, StockService)
    finally:
        from erp_core.db import close_pool

        await close_pool()


async def test_items_service_reads_many_items_in_one_call(
    inventory_tenants: dict[str, Any],
) -> None:
    """``inventory.items`` (issue #348): live items by id, unknown ids absent."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    ids = await _seed_stocked_item(app)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        found = await ItemsService().items(
            admin, tenant_id=tenant_id, ids=[ids["item"], UUID(int=7), None]
        )
        assert list(found) == [UUID(ids["item"])]
        assert found[UUID(ids["item"])].item_name == "Stocked"
        assert await ItemsService().items(admin, tenant_id=tenant_id, ids=[]) == {}
        # Another tenant's id is unknown here.
        assert await ItemsService().items(admin, tenant_id=UUID(int=3), ids=[ids["item"]]) == {}
    finally:
        await admin.close()


async def test_stock_service_reports_a_stock_entrys_state(
    inventory_tenants: dict[str, Any],
) -> None:
    """Sales cancels the entry its delivery note posted through ``entry_state``."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    await _seed_stocked_item(app)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        entry_id = await admin.fetchval(
            "SELECT id FROM inventory.stock_entry WHERE tenant_id = $1 AND docstatus = 1 LIMIT 1",
            tenant_id,
        )
        state = await StockService().entry_state(admin, tenant_id=tenant_id, entry_id=entry_id)
        assert state is not None
        assert (state.docstatus, state.version) == (1, 2)
        assert (
            await StockService().entry_state(admin, tenant_id=tenant_id, entry_id=UUID(int=9))
            is None
        )
    finally:
        await admin.close()


async def test_items_service_provided_through_registry(
    inventory_tenants: dict[str, Any],
) -> None:
    from erp_core.sdk import build_engine_registries

    registries = await build_engine_registries()
    try:
        assert isinstance(registries.services.optional(ITEMS_SERVICE), ItemsService)
    finally:
        from erp_core.db import close_pool

        await close_pool()


class _Counting:
    """Count the queries a service sends through one connection."""

    def __init__(self, connection: asyncpg.Connection) -> None:
        self.connection = connection
        self.queries = 0

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self.connection, name)
        if name not in {"fetch", "fetchrow", "fetchval", "execute"}:
            return attribute

        async def counted(*args: Any, **kwargs: Any) -> Any:
            self.queries += 1
            return await attribute(*args, **kwargs)

        return counted


async def test_inventory_services_stay_in_their_tenant_and_batch(
    inventory_tenants: dict[str, Any],
) -> None:
    """Tenant B gets nothing for tenant A's entry or items; many items cost one query."""
    app = app_for(inventory_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = inventory_tenants["tenant_id"]
    other_id = inventory_tenants["other"]["tenant_id"]
    ids = await _seed_stocked_item(app)
    more = [
        (
            await api_request(
                app,
                "POST",
                f"/api/v1/resource/{ITEM}",
                json={"item_code": f"BATCH-{n}", "item_name": f"Batch {n}"},
            )
        ).json()["id"]
        for n in range(3)
    ]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        entry_id = await admin.fetchval(
            "SELECT id FROM inventory.stock_entry WHERE tenant_id = $1 LIMIT 1", tenant_id
        )
        assert (
            await StockService().entry_state(admin, tenant_id=other_id, entry_id=entry_id) is None
        )
        assert await ItemsService().items(admin, tenant_id=other_id, ids=[ids["item"]]) == {}
        counting = _Counting(admin)
        connection: Any = counting
        found = await ItemsService().items(
            connection, tenant_id=tenant_id, ids=[ids["item"], *more]
        )
        assert len(found) == 4
        assert counting.queries == 1
    finally:
        await admin.close()
