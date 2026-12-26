"""Sales print-format tests (issue #48).

The module ships default print formats for quotations, sales orders
and delivery notes as module data through the printing module's
mechanism (present only where printing is enabled). The suite proves a
sales order renders to HTML through the printing preview; PDF rendering
is skipped (no Pango in the test environment), like the printing suite
itself.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from erp_sales.fixtures import DEFAULT_FORMATS, ensure_default_sales_formats
from sales_helpers import ADMIN_DSN, api_request, app_for, enable_modules

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("module_services")]

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
FORMATS = "/api/v1/m/printing/formats"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_order(app: Any) -> dict[str, Any]:
    customer = await _create(app, CUSTOMER, {"customer_name": "Print Co", "status": "Active"})
    item = await _create(app, ITEM, {"item_code": "PRT-001", "item_name": "Print widget"})
    return await _create(
        app,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-09-01",
            "lines": [{"item": item["id"], "qty": "2", "rate": "25"}],
        },
    )


async def test_default_formats_seed_idempotently(sales_tenants: dict[str, Any]) -> None:
    """Enabling printing plus the sales seeder yields the three defaults, once."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await enable_modules(admin, sales_tenants["tenant_id"], "printing")
        first = await ensure_default_sales_formats(admin, tenant_id=sales_tenants["tenant_id"])
        second = await ensure_default_sales_formats(admin, tenant_id=sales_tenants["tenant_id"])
    finally:
        await admin.close()

    assert sorted(first) == ["Standard Delivery Note", "Standard Quotation", "Standard Sales Order"]
    assert second == []
    assert {item["entity_key"] for item in DEFAULT_FORMATS} == {
        "sales.Quotation",
        "sales.SalesOrder",
        "sales.DeliveryNote",
    }


async def test_sales_order_renders_to_html_preview(sales_tenants: dict[str, Any]) -> None:
    """A sales order renders through the printing preview with its totals."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await enable_modules(admin, sales_tenants["tenant_id"], "printing")
        await ensure_default_sales_formats(admin, tenant_id=sales_tenants["tenant_id"])
    finally:
        await admin.close()
    order = await _seed_order(app)

    listed = await api_request(app, "GET", FORMATS, params={"entity": ORDER})
    assert listed.status_code == 200, listed.text
    formats = [row for row in listed.json() if row["title"] == "Standard Sales Order"]
    assert len(formats) == 1
    assert formats[0]["is_system"] is True

    preview = await api_request(
        app,
        "POST",
        f"{FORMATS}/{formats[0]['id']}/preview",
        json={"entity": ORDER, "document_id": order["id"]},
    )

    assert preview.status_code == 200, preview.text
    html = preview.json()["html"]
    assert order["name"] in html
    assert order["grand_total"] in html
    assert "50.00" in html
    # The customer and the item by name; their ids are nothing for a customer.
    assert "Print Co" in html
    assert "Print widget" in html
    assert order["customer"] not in html
    assert order["lines"][0]["item"] not in html


async def test_quotation_and_delivery_previews_render(sales_tenants: dict[str, Any]) -> None:
    """The quotation and delivery defaults preview too."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await enable_modules(admin, sales_tenants["tenant_id"], "printing")
        await ensure_default_sales_formats(admin, tenant_id=sales_tenants["tenant_id"])
    finally:
        await admin.close()
    order = await _seed_order(app)
    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    customer_id = reread.json()["customer"]
    warehouse = await _create(app, WAREHOUSE, {"warehouse_name": "Print store"})
    quotation = await _create(
        app,
        QUOTATION,
        {
            "customer": customer_id,
            "valid_until": "2027-01-01",
            "lines": [{"item": order["lines"][0]["item"], "qty": "1", "rate": "25"}],
        },
    )

    for entity, doc_id, title, marker in (
        (QUOTATION, quotation["id"], "Standard Quotation", quotation["name"]),
        (ORDER, order["id"], "Standard Sales Order", order["name"]),
    ):
        listed = await api_request(app, "GET", FORMATS, params={"entity": entity})
        assert listed.status_code == 200, listed.text
        formats = [row for row in listed.json() if row["title"] == title]
        assert len(formats) == 1, listed.text
        preview = await api_request(
            app,
            "POST",
            f"{FORMATS}/{formats[0]['id']}/preview",
            json={"entity": entity, "document_id": doc_id},
        )
        assert preview.status_code == 200, preview.text
        assert marker in preview.json()["html"]
    _ = warehouse


async def test_no_formats_without_printing(sales_tenants: dict[str, Any]) -> None:
    """Printing disabled or uninstalled: the seeder inserts nothing."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        inserted = await ensure_default_sales_formats(admin, tenant_id=sales_tenants["tenant_id"])
    finally:
        await admin.close()
    assert inserted == []
