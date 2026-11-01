"""Scratch smoke for the purchasing flow (deleted before finishing)."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

sys.path.insert(0, "modules/purchasing/tests")

from purchasing_helpers import ADMIN_DSN, add_user, api_request, app_for, cleanup_tenant, make_member

import asyncpg


async def main() -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_member(admin, "smoke", ["Tenant Admin"])
    tenant_id = shop["tenant_id"]
    manager = await add_user(admin, tenant_id, "manager", "Purchase Manager")
    for module in ("core", "inventory", "purchasing"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    try:
        mgr = app_for(manager, ("Purchase Manager", "Purchase User", "Stock Manager"))
        adm = app_for(shop, ("Tenant Admin",))

        async def call(app: Any, method: str, path: str, **kw: Any) -> Any:
            r = await api_request(app, method, path, **kw)
            print(method, path.split("?")[0][-60:], r.status_code)
            if r.status_code >= 400:
                print(r.text[:1500])
                raise SystemExit(1)
            return r.json()

        supplier = await call(
            mgr, "POST", "/api/v1/resource/purchasing.Supplier", json={"supplier_name": "Acme"}
        )
        item = await call(
            mgr, "POST", "/api/v1/resource/inventory.Item", json={"item_code": "W-1", "item_name": "W"}
        )
        wh = await call(
            mgr, "POST", "/api/v1/resource/inventory.Warehouse", json={"warehouse_name": "Main"}
        )
        order = await call(
            mgr,
            "POST",
            "/api/v1/resource/purchasing.PurchaseOrder",
            json={
                "supplier": supplier["id"],
                "order_date": "2026-03-01",
                "lines": [{"item": item["id"], "qty": "10", "rate": "100", "tax_rate": "10"}],
            },
        )
        print("totals:", order["subtotal"], order["tax_total"], order["grand_total"], order["approval_cents"])
        order = await call(
            mgr,
            "POST",
            f"/api/v1/resource/purchasing.PurchaseOrder/{order['id']}/actions/Submit for Approval",
            json={"version": order["version"]},
        )
        print("state:", order["workflow_state"])
        order = await call(
            mgr,
            "POST",
            f"/api/v1/resource/purchasing.PurchaseOrder/{order['id']}/actions/Approve",
            json={"version": order["version"]},
        )
        print("state:", order["workflow_state"], "docstatus:", order["docstatus"], "status:", order["status"])

        made = await call(
            mgr,
            "POST",
            f"/api/v1/purchasing/orders/{order['id']}/make-receipt",
            json={"warehouse": wh["id"], "posting_date": "2026-03-05"},
        )
        receipt = await call(
            mgr, "GET", f"/api/v1/resource/purchasing.PurchaseReceipt/{made['receipt']['id']}"
        )
        print("receipt lines:", receipt["lines"])
        receipt = await call(
            mgr,
            "POST",
            f"/api/v1/resource/purchasing.PurchaseReceipt/{receipt['id']}/actions/submit",
            json={"version": receipt["version"]},
        )
        print("receipt submitted, stock_entry:", receipt["stock_entry"])
        bal = await call(mgr, "GET", f"/api/v1/inventory/stock?item={item['id']}")
        print("balance:", bal)
        order2 = await call(mgr, "GET", f"/api/v1/resource/purchasing.PurchaseOrder/{order['id']}")
        print("order status:", order2["status"])

        receipt = await call(
            mgr,
            "POST",
            f"/api/v1/resource/purchasing.PurchaseReceipt/{receipt['id']}/actions/cancel",
            json={"version": receipt["version"]},
        )
        print("receipt cancelled")
        bal = await call(mgr, "GET", f"/api/v1/inventory/stock?item={item['id']}")
        print("balance after cancel:", bal)
        order3 = await call(mgr, "GET", f"/api/v1/resource/purchasing.PurchaseOrder/{order['id']}")
        print("order status:", order3["status"])
    finally:
        await cleanup_tenant(admin, tenant_id, [shop["user_id"], manager["user_id"]])
        await admin.close()


asyncio.run(main())
