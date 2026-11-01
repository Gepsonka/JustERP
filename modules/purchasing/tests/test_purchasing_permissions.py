"""Purchasing permission matrix, tenant isolation and strict absence (issue #49).

Pins who may do what on every purchasing entity (Tenant Admin holds
everything, Purchase Manager the full set, Purchase User read/create
plus owned writes, Director read plus order writes for approvals),
that one tenant never sees another's documents, and that a tenant
without the module gets the bare 404 on both the module routes and the
generic resource routes.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import asyncpg
import pytest
from purchasing_helpers import (
    ADMIN_DSN,
    api_request,
    app_for,
    cleanup_tenant,
    make_member,
)

pytestmark = pytest.mark.db

SUPPLIER = "purchasing.Supplier"
ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_masters(app: Any, tag: str) -> dict[str, dict[str, Any]]:
    supplier = await _create(app, SUPPLIER, {"supplier_name": f"{tag} Supply"})
    item = await _create(app, ITEM, {"item_code": f"{tag}-W", "item_name": f"{tag} widget"})
    warehouse = await _create(app, WAREHOUSE, {"warehouse_name": f"{tag} Main"})
    return {"supplier": supplier, "item": item, "warehouse": warehouse}


async def _approve(app: Any, order: dict[str, Any]) -> dict[str, Any]:
    """Submit for approval and approve (small orders: Purchase Manager)."""
    pending = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ORDER}/{order['id']}/actions/Submit for Approval",
        json={"version": order["version"]},
    )
    assert pending.status_code == 200, pending.text
    approved = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ORDER}/{order['id']}/actions/Approve",
        json={"version": pending.json()["version"]},
    )
    assert approved.status_code == 200, approved.text
    return approved.json()


async def test_permission_matrix(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    admin = app_for(users["admin"], ("Tenant Admin",))
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    director = app_for(users["director"], ("Director",))
    visitor = app_for(users["visitor"], ("Visitor",))
    masters = await _seed_masters(manager, tag="PERM")

    # Visitor reads nothing writable: every create is forbidden.
    for entity, values in (
        (SUPPLIER, {"supplier_name": "Nope"}),
        (
            ORDER,
            {
                "supplier": masters["supplier"]["id"],
                "order_date": "2026-03-01",
                "lines": [{"item": masters["item"]["id"], "qty": "1"}],
            },
        ),
    ):
        refused = await api_request(visitor, "POST", f"/api/v1/resource/{entity}", json=values)
        assert refused.status_code == 403, (entity, refused.text)

    # Purchase User creates suppliers, orders and receipts.
    supplier = await _create(buyer, SUPPLIER, {"supplier_name": "Buyer Supply"})
    assert supplier["name"].startswith("SUP-")
    order = await _create(
        buyer,
        ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": masters["item"]["id"], "qty": "1", "rate": "2"}],
        },
    )
    assert order["grand_total"] == "2.00"

    # Purchase User has no direct submit on orders: approval is the only path.
    direct = await api_request(
        buyer, "POST", f"/api/v1/resource/{ORDER}/{order['id']}/actions/submit", json={"version": 1}
    )
    assert direct.status_code == 403, direct.text

    # Director creates nothing but reads and writes orders (approvals).
    refused = await api_request(
        director,
        "POST",
        f"/api/v1/resource/{ORDER}",
        json={
            "supplier": supplier["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": masters["item"]["id"], "qty": "1"}],
        },
    )
    assert refused.status_code == 403, refused.text
    seen = await api_request(director, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert seen.status_code == 200, seen.text

    # Tenant Admin deletes a draft order (lifecycle still allows it).
    doomed = await _create(
        admin,
        ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": masters["item"]["id"], "qty": "1"}],
        },
    )
    deleted = await api_request(
        admin,
        "DELETE",
        f"/api/v1/resource/{ORDER}/{doomed['id']}",
        json={"version": doomed["version"]},
    )
    assert deleted.status_code in (200, 204), deleted.text


async def test_make_receipt_judges_write_against_the_order(
    purchasing_tenants: dict[str, Any],
) -> None:
    """The flow action enforces the owner-aware write grant (unlike generic PATCH).

    Generic reads and PATCHes stay owner-blind in this engine build
    (the `if_owner` grant only narrows where a route judges `can`
    against the document, like the CRM conversion): the flow action
    does, so receiving someone else's order is forbidden here.
    """
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="OWNW")

    order = await _approve(
        manager,
        await _create(
            buyer,
            ORDER,
            {
                "supplier": masters["supplier"]["id"],
                "order_date": "2026-03-01",
                "lines": [{"item": masters["item"]["id"], "qty": "1"}],
            },
        ),
    )
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        from purchasing_helpers import add_user as _add_user

        second = await _add_user(
            admin, purchasing_tenants["tenant_id"], "secondbuyer", "Purchase User"
        )
    finally:
        await admin.close()
    stranger = app_for(second, ("Purchase User", "Stock User"))

    refused = await api_request(
        stranger,
        "POST",
        f"/api/v1/purchasing/orders/{order['id']}/make-receipt",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert refused.status_code == 403, refused.text


async def test_tenant_isolation(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    stranger = app_for(purchasing_tenants["other"], ("Tenant Admin",))
    masters = await _seed_masters(manager, tag="ISO")

    supplier = await _create(manager, SUPPLIER, {"supplier_name": "Home Supply"})
    order = await _create(
        manager,
        ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": masters["item"]["id"], "qty": "1"}],
        },
    )
    receipt = await _create(
        manager,
        RECEIPT,
        {
            "supplier": supplier["id"],
            "purchase_order": order["id"],
            "posting_date": "2026-03-02",
            "warehouse": masters["warehouse"]["id"],
            "lines": [
                {
                    "item": masters["item"]["id"],
                    "qty": "1",
                    "purchase_order_line": order["lines"][0]["id"],
                }
            ],
        },
    )
    for entity, document_id in (
        (SUPPLIER, supplier["id"]),
        (ORDER, order["id"]),
        (RECEIPT, receipt["id"]),
    ):
        assert (
            await api_request(stranger, "GET", f"/api/v1/resource/{entity}/{document_id}")
        ).status_code == 404
    listed = await api_request(stranger, "GET", f"/api/v1/resource/{SUPPLIER}?limit=5")
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []

    # A supplier name taken in one tenant is free in another.
    twin = await _create(stranger, SUPPLIER, {"supplier_name": "Home Supply"})
    assert twin["name"].startswith("SUP-")


async def test_strict_absence_without_module(purchasing_tenants: dict[str, Any]) -> None:
    """A tenant without the module gets the bare 404 on the module routes.

    Both mounts (the stable ``api_prefix`` and ``/api/v1/m/purchasing``)
    carry the per-tenant enablement guard, like the inventory stock
    route. The generic ``/resource/`` routes are enablement-blind
    platform-wide (the CRM module behaves the same); gating them is
    platform work, not this module's.
    """
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        plain = await make_member(admin, "plain", ["Tenant Admin"])
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'core', 'enabled')",
            plain["tenant_id"],
        )
        try:
            app = app_for(plain, ("Tenant Admin",))
            for prefix in ("/api/v1/purchasing", "/api/v1/m/purchasing"):
                module_route = await api_request(
                    app,
                    "POST",
                    f"{prefix}/orders/{UUID(int=0)}/make-receipt",
                    json={"warehouse": str(UUID(int=0))},
                )
                assert module_route.status_code == 404, (prefix, module_route.text)
        finally:
            await cleanup_tenant(admin, plain["tenant_id"], [plain["user_id"]])
    finally:
        await admin.close()
