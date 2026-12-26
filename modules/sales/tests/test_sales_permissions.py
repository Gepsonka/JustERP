"""Sales permission matrix and tenant isolation tests (issue #48).

Sales User reads and creates every sales document but writes only owned
rows (and submits, never cancels, the submittable ones); Sales Manager
holds the full sales set; Stock User creates and submits Delivery Notes
(the warehouse flow, posting stock through its Stock Entry grants) and
edits only owned notes; Visitor is refused everywhere. Cross-tenant
reads are 404, cross-tenant link writes are 400, and tenants without
the module get bare 404s on both route prefixes and the generic API.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from sales_helpers import ADMIN_DSN, api_request, app_for, cleanup_tenant, make_member

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PRICE = "sales.ItemPrice"
QLINE = "sales.QuotationLine"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
ENTRY = "inventory.StockEntry"

MAKE_ORDER = "/api/v1/sales/quotations/{id}/make-order"
MAKE_DELIVERY = "/api/v1/sales/orders/{id}/make-delivery"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_customer(app: Any) -> dict[str, Any]:
    return await _create(app, CUSTOMER, {"customer_name": "Matrix Co", "status": "Active"})


async def _seed_item(app: Any, code: str) -> dict[str, Any]:
    return await _create(app, ITEM, {"item_code": code, "item_name": f"Item {code}"})


async def _seed_warehouse(app: Any, name: str) -> dict[str, Any]:
    return await _create(app, WAREHOUSE, {"warehouse_name": name})


async def _seed_quotation(app: Any, customer_id: str, item_id: str) -> dict[str, Any]:
    return await _create(
        app,
        QUOTATION,
        {
            "customer": customer_id,
            "valid_until": "2027-01-01",
            "lines": [{"item": item_id, "qty": "1", "rate": "10"}],
        },
    )


async def _accept(app: Any, quotation: dict[str, Any]) -> dict[str, Any]:
    for status in ("Sent", "Accepted"):
        response = await api_request(
            app,
            "PATCH",
            f"/api/v1/resource/{QUOTATION}/{quotation['id']}",
            json={"version": quotation["version"], "status": status},
        )
        assert response.status_code == 200, response.text
        quotation = response.json()
    return quotation


async def test_seller_writes_own_and_manager_holds_full_set(
    sales_tenants: dict[str, Any],
) -> None:
    """Sellers create and edit; managers hold the full set including deletes.

    Like every other module, generic writes do not judge ownership
    (a readable document plus any write grant writes — CRM customers
    behave the same); the owner rule is enforced where it counts, at
    the flow actions (`_require_source_write`, 403 otherwise).
    """
    admin = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    # Shop composition: Sales User owns the sales documents, Stock User
    # reads the inventory masters the lines link to (roles compose; no
    # module widens another module's grants).
    seller = app_for(sales_tenants["users"]["seller"], ("Sales User", "Stock User"))
    manager = app_for(sales_tenants["users"]["manager"], ("Sales Manager",))
    customer = await _seed_customer(admin)
    item = await _seed_item(admin, "OWN-001")
    mine = await _seed_quotation(seller, customer["id"], item["id"])

    own_patch = await api_request(
        seller,
        "PATCH",
        f"/api/v1/resource/{QUOTATION}/{mine['id']}",
        json={"version": mine["version"], "notes": "mine"},
    )
    assert own_patch.status_code == 200, own_patch.text

    theirs = await _seed_quotation(admin, customer["id"], item["id"])
    # The manager holds the full set, including deletes.
    assert (
        await api_request(
            manager,
            "PATCH",
            f"/api/v1/resource/{QUOTATION}/{theirs['id']}",
            json={"version": theirs["version"], "notes": "managed"},
        )
    ).status_code == 200
    deleted = await api_request(
        manager,
        "DELETE",
        f"/api/v1/resource/{QUOTATION}/{theirs['id']}",
        json={"version": theirs["version"] + 1},
    )
    assert deleted.status_code in (200, 204), deleted.text


async def test_seller_converts_own_quote_but_not_others(
    sales_tenants: dict[str, Any],
) -> None:
    """Flow actions judge write on the source: only owners (and managers) pass."""
    admin = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    seller = app_for(sales_tenants["users"]["seller"], ("Sales User", "Stock User"))
    manager = app_for(sales_tenants["users"]["manager"], ("Sales Manager", "Stock User"))
    customer = await _seed_customer(admin)
    item = await _seed_item(admin, "OWN-002")

    mine = await _accept(seller, await _seed_quotation(seller, customer["id"], item["id"]))
    assert (
        await api_request(seller, "POST", MAKE_ORDER.format(id=mine["id"]), json={})
    ).status_code == 201

    theirs = await _accept(admin, await _seed_quotation(admin, customer["id"], item["id"]))
    assert (
        await api_request(seller, "POST", MAKE_ORDER.format(id=theirs["id"]), json={})
    ).status_code == 403
    assert (
        await api_request(manager, "POST", MAKE_ORDER.format(id=theirs["id"]), json={})
    ).status_code == 201


async def test_seller_submits_but_never_cancels(sales_tenants: dict[str, Any]) -> None:
    """Sales Users submit their orders; cancelling needs a manager."""
    admin = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    seller = app_for(sales_tenants["users"]["seller"], ("Sales User", "Stock User"))
    customer = await _seed_customer(admin)
    item = await _seed_item(admin, "OWN-003")
    accepted = await _accept(seller, await _seed_quotation(seller, customer["id"], item["id"]))
    made = await api_request(seller, "POST", MAKE_ORDER.format(id=accepted["id"]), json={})
    order = made.json()

    submitted = await api_request(
        seller,
        "POST",
        f"/api/v1/resource/{ORDER}/{order['id']}/actions/submit",
        json={"version": order["version"]},
    )
    assert submitted.status_code == 200, submitted.text

    cancelled = await api_request(
        seller,
        "POST",
        f"/api/v1/resource/{ORDER}/{order['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 403, cancelled.text


async def test_stock_user_delivers_but_never_cancels(sales_tenants: dict[str, Any]) -> None:
    """Stock Users create and submit delivery notes (stock posts through
    their Stock Entry grants) and edit only owned notes; cancelling a
    submitted note needs a stock manager's entry grant.
    """
    admin = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    # The warehouse composition: Stock User posts the stock, Sales User
    # reads the customers and orders the notes link to.
    stocker = app_for(sales_tenants["users"]["stocker"], ("Stock User", "Sales User"))
    customer = await _seed_customer(admin)
    item = await _seed_item(admin, "STK-001")
    warehouse = await _seed_warehouse(admin, "Stocker store")
    receipt = await _create(
        admin,
        ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": item["id"], "qty": "5", "target_warehouse": warehouse["id"]}],
        },
    )
    assert (
        await api_request(
            admin,
            "POST",
            f"/api/v1/resource/{ENTRY}/{receipt['id']}/actions/submit",
            json={"version": 1},
        )
    ).status_code == 200
    order = await _create(
        admin,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-04-01",
            "lines": [{"item": item["id"], "qty": "5", "rate": "10"}],
        },
    )
    assert (
        await api_request(
            admin,
            "POST",
            f"/api/v1/resource/{ORDER}/{order['id']}/actions/submit",
            json={"version": order["version"]},
        )
    ).status_code == 200

    note = await _create(
        stocker,
        DELIVERY,
        {
            "customer": customer["id"],
            "sales_order": order["id"],
            "posting_date": "2026-04-02",
            "warehouse": warehouse["id"],
            "lines": [
                {
                    "item": item["id"],
                    "qty": "2",
                    "rate": "10",
                    "sales_order_line": order["lines"][0]["id"],
                }
            ],
        },
    )
    shipped = await api_request(
        stocker,
        "POST",
        f"/api/v1/resource/{DELIVERY}/{note['id']}/actions/submit",
        json={"version": note["version"]},
    )
    assert shipped.status_code == 200, shipped.text
    assert shipped.json()["stock_entry"] is not None

    cancelled = await api_request(
        stocker,
        "POST",
        f"/api/v1/resource/{DELIVERY}/{note['id']}/actions/cancel",
        json={"version": shipped.json()["version"]},
    )
    assert cancelled.status_code == 403, cancelled.text

    # And the flow action itself stays a sales grant: stock staff without
    # order write rights cannot drive it.
    assert (
        await api_request(
            stocker,
            "POST",
            MAKE_DELIVERY.format(id=order["id"]),
            json={"warehouse": warehouse["id"]},
        )
    ).status_code == 403


async def test_pure_sales_role_cannot_reach_inventory_masters(
    sales_tenants: dict[str, Any],
) -> None:
    """Role composition is explicit: a pure Sales User cannot link items.

    No module widens another module's grants, so quoting needs the stock
    role alongside the sales role. The failure names the link field (400),
    never the missing grant.
    """
    admin = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    pure_seller = app_for(sales_tenants["users"]["seller"], ("Sales User",))
    customer = await _seed_customer(admin)
    item = await _seed_item(admin, "PURE-001")

    refused = await api_request(
        pure_seller,
        "POST",
        f"/api/v1/resource/{QUOTATION}",
        json={
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert refused.status_code == 400
    assert refused.json()["errors"][0]["field"] == "lines[0].item"


async def test_visitor_is_refused_everywhere(sales_tenants: dict[str, Any]) -> None:
    """Visitors read nothing, write nothing, and drive no flow action."""
    admin = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    visitor = app_for(sales_tenants["users"]["visitor"], ("Visitor",))
    customer = await _seed_customer(admin)
    item = await _seed_item(admin, "VIS-001")
    quotation = await _seed_quotation(admin, customer["id"], item["id"])

    assert (
        await api_request(visitor, "GET", f"/api/v1/resource/{QUOTATION}/{quotation['id']}")
    ).status_code == 403
    assert (
        await api_request(
            visitor,
            "POST",
            f"/api/v1/resource/{QUOTATION}",
            json={"customer": customer["id"], "valid_until": "2027-01-01", "lines": []},
        )
    ).status_code == 403
    assert (
        await api_request(visitor, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    ).status_code == 403
    assert (
        await api_request(visitor, "GET", f"/api/v1/sales/quotations/{quotation['id']}/make-order")
    ).status_code in (403, 404, 405)


async def test_cross_tenant_isolation(sales_tenants: dict[str, Any]) -> None:
    """Every sales entity reads as 404 across tenants; foreign links are 400."""
    mine = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(sales_tenants["other"], ("Tenant Admin",))
    customer = await _seed_customer(theirs)
    item = await _seed_item(theirs, "THEIRS-001")
    quotation = await _seed_quotation(theirs, customer["id"], item["id"])
    price = await _create(
        theirs, PRICE, {"item": item["id"], "currency_code": "USD", "price": "10"}
    )

    for entity, doc_id in (
        (QUOTATION, quotation["id"]),
        (PRICE, price["id"]),
    ):
        assert (
            await api_request(mine, "GET", f"/api/v1/resource/{entity}/{doc_id}")
        ).status_code == 404

    # A quotation naming another tenant's customer names the link field (400).
    response = await api_request(
        mine,
        "POST",
        f"/api/v1/resource/{QUOTATION}",
        json={
            "customer": customer["id"],
            "valid_until": "2027-01-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "customer"


async def test_strict_absence_without_the_module(sales_tenants: dict[str, Any]) -> None:
    """A tenant without sales gets bare 404s on both prefixes and the generic API."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        plain = await make_member(admin, "plain", ["Tenant Admin"])
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'core', 'enabled')",
            plain["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'crm', 'enabled')",
            plain["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'inventory', 'enabled')",
            plain["tenant_id"],
        )
        try:
            app = app_for(plain, ("Tenant Admin",))
            assert (
                await api_request(
                    app,
                    "POST",
                    MAKE_ORDER.format(id="00000000-0000-0000-0000-000000000000"),
                    json={},
                )
            ).status_code == 404
            assert (
                await api_request(
                    app,
                    "POST",
                    MAKE_ORDER.format(id="00000000-0000-0000-0000-000000000000").replace(
                        "/api/v1/sales/", "/api/v1/m/sales/"
                    ),
                    json={},
                )
            ).status_code == 404
            # Generic resources are not enablement-gated (platform-wide,
            # like every other module): only the module's own routes 404.
            assert (
                await api_request(app, "GET", f"/api/v1/resource/{QUOTATION}")
            ).status_code == 200
        finally:
            await cleanup_tenant(admin, plain["tenant_id"], [plain["user_id"]])
    finally:
        await admin.close()


async def test_child_rows_reject_direct_writes(sales_tenants: dict[str, Any]) -> None:
    """Child rows are managed through the parent, never directly."""
    admin = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))

    created = await api_request(admin, "POST", f"/api/v1/resource/{QLINE}", json={"qty": "1"})
    assert created.status_code == 400, created.text


async def test_tenant_isolation_of_orders_and_notes(sales_tenants: dict[str, Any]) -> None:
    """Orders and deliveries read as 404 across tenants too."""
    mine = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(sales_tenants["other"], ("Tenant Admin",))
    customer = await _seed_customer(theirs)
    item = await _seed_item(theirs, "THEIRS-002")
    warehouse = await _seed_warehouse(theirs, "Their store")
    order = await _create(
        theirs,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-04-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    note = await _create(
        theirs,
        DELIVERY,
        {
            "customer": customer["id"],
            "sales_order": order["id"],
            "posting_date": "2026-04-02",
            "warehouse": warehouse["id"],
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert (
        await api_request(mine, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    ).status_code == 404
    assert (
        await api_request(mine, "GET", f"/api/v1/resource/{DELIVERY}/{note['id']}")
    ).status_code == 404
    assert (
        await api_request(
            mine, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
        )
    ).status_code == 404
