"""Conversion route access: tenant isolation and source grants (issue #60).

A conversion reads the source through the generic read path, so another
tenant's real source id is a 404. The route requires the source ``read``
grant, and the caller's owner-aware ``write`` grant is judged against
the loaded source — a role that may read but not write the source gets
a 403 before any invoice is created.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import api_request, app_for, connect_admin, create_doc

pytestmark = pytest.mark.db

SALES_ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PURCHASE_ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"
CUSTOMER = "crm.Customer"
SUPPLIER = "purchasing.Supplier"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"

ROUTES = {
    "sales-order": ("/{id}/make-invoice", "/api/v1/invoicing/sales-orders"),
    "delivery-note": ("/{id}/make-invoice", "/api/v1/invoicing/delivery-notes"),
    "purchase-order": ("/{id}/make-invoice", "/api/v1/invoicing/purchase-orders"),
    "purchase-receipt": ("/{id}/make-invoice", "/api/v1/invoicing/purchase-receipts"),
}


def _path(name: str, source_id: Any) -> str:
    return f"{ROUTES[name][1]}/{source_id}/make-invoice"


async def _drafts(app: Any, *, tag: str) -> dict[str, Any]:
    """Draft source documents of every kind (owners: the caller)."""
    customer = await create_doc(app, CUSTOMER, {"customer_name": f"{tag} Customer"})
    supplier = await create_doc(app, SUPPLIER, {"supplier_name": f"{tag} Supplier"})
    item = await create_doc(app, ITEM, {"item_code": f"{tag}-I", "item_name": f"{tag} item"})
    warehouse = await create_doc(app, WAREHOUSE, {"warehouse_name": f"{tag} Warehouse"})
    sales_order = await create_doc(
        app,
        SALES_ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    delivery = await create_doc(
        app,
        DELIVERY,
        {
            "customer": customer["id"],
            "sales_order": sales_order["id"],
            "posting_date": "2026-02-01",
            "warehouse": warehouse["id"],
            "lines": [
                {
                    "item": item["id"],
                    "qty": "1",
                    "rate": "10",
                    "sales_order_line": sales_order["lines"][0]["id"],
                }
            ],
        },
    )
    purchase_order = await create_doc(
        app,
        PURCHASE_ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    receipt = await create_doc(
        app,
        RECEIPT,
        {
            "supplier": supplier["id"],
            "purchase_order": purchase_order["id"],
            "posting_date": "2026-02-01",
            "warehouse": warehouse["id"],
            "lines": [
                {
                    "item": item["id"],
                    "qty": "1",
                    "rate": "10",
                    "purchase_order_line": purchase_order["lines"][0]["id"],
                }
            ],
        },
    )
    return {
        "sales-order": sales_order,
        "delivery-note": delivery,
        "purchase-order": purchase_order,
        "purchase-receipt": receipt,
    }


@pytest.fixture
def both_modules(sales_tenant: dict[str, Any], purchasing_tenant: dict[str, Any]) -> dict[str, Any]:
    """The shared fixture instance with Sales and Purchasing both enabled."""
    del purchasing_tenant
    return sales_tenant


async def test_foreign_source_ids_are_404(both_modules: dict[str, Any]) -> None:
    tenants = both_modules
    ours = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(tenants["other"], ("Tenant Admin",))
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " SELECT $1, module, 'enabled' FROM meta.tenant_module"
            " WHERE tenant_id = $2 AND module IN ('crm', 'inventory', 'sales', 'purchasing')"
            " ON CONFLICT DO NOTHING",
            tenants["other"]["tenant_id"],
            tenants["tenant_id"],
        )
    finally:
        await admin.close()
    foreign = await _drafts(theirs, tag="FOREIGN")
    for name, document in foreign.items():
        response = await api_request(ours, "POST", _path(name, document["id"]), json={})
        assert response.status_code == 404, (name, response.text)


async def test_visitor_cannot_read_the_source(both_modules: dict[str, Any]) -> None:
    tenants = both_modules
    admin_app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    ours = await _drafts(admin_app, tag="OURS")
    visitor = app_for(tenants["users"]["visitor"], ("Visitor",))
    for name, document in ours.items():
        response = await api_request(visitor, "POST", _path(name, document["id"]), json={})
        assert response.status_code == 403, (name, response.text)


async def test_role_without_source_write_is_403(both_modules: dict[str, Any]) -> None:
    tenants = both_modules
    admin_app = app_for(
        tenants["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    ours = await _drafts(admin_app, tag="OWNED")

    # Sales User / Purchase User may read but write only their own documents;
    # these are owned by the admin.
    sales_role = app_for(tenants["users"]["clerk"], ("Invoicing User", "Sales User"))
    for name in ("sales-order", "delivery-note"):
        response = await api_request(sales_role, "POST", _path(name, ours[name]["id"]), json={})
        assert response.status_code == 403, (name, response.text)
    purchase_role = app_for(tenants["users"]["clerk"], ("Invoicing User", "Purchase User"))
    for name in ("purchase-order", "purchase-receipt"):
        response = await api_request(purchase_role, "POST", _path(name, ours[name]["id"]), json={})
        assert response.status_code == 403, (name, response.text)
    # Nothing was drafted by the refused calls.
    admin = await connect_admin()
    try:
        count = await admin.fetchval(
            "SELECT (SELECT count(*) FROM invoicing.sales_invoice WHERE tenant_id = $1)"
            " + (SELECT count(*) FROM invoicing.purchase_invoice WHERE tenant_id = $1)",
            tenants["tenant_id"],
        )
        assert count == 0
    finally:
        await admin.close()


async def test_make_invoice_requires_a_submitted_source(both_modules: dict[str, Any]) -> None:
    """The draft fixtures above prove the docstatus guard is reachable."""
    tenants = both_modules
    admin_app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    ours = await _drafts(admin_app, tag="DRAFT590")
    response = await api_request(
        admin_app, "POST", _path("sales-order", ours["sales-order"]["id"]), json={}
    )
    assert response.status_code == 400, response.text
    assert "not submitted" in response.text
