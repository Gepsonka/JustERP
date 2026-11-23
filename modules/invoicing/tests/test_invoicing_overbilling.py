"""Over-billing across both source levels (issue #60 review).

A line may name only a delivery/receipt line (the generic resource API
accepts it), so the submit path must derive the order line from it and
count the quantity against both caps. These tests hand-build such lines
for sales and purchase, in both directions (delivery first, order
first), and prove partial delivery/receipt conversions leave exactly the
rest open.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import api_request, app_for, create_doc, submit_doc

pytestmark = pytest.mark.db

SALES_INVOICE = "invoicing.SalesInvoice"
PURCHASE_INVOICE = "invoicing.PurchaseInvoice"
SALES_ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PURCHASE_ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"
CUSTOMER = "crm.Customer"
SUPPLIER = "purchasing.Supplier"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
STOCK_ENTRY = "inventory.StockEntry"


async def _sales_masters(app: Any) -> dict[str, Any]:
    customer = await create_doc(app, CUSTOMER, {"customer_name": "ACME"})
    item = await create_doc(app, ITEM, {"item_code": "OB-W", "item_name": "OB widget"})
    warehouse = await create_doc(app, WAREHOUSE, {"warehouse_name": "OB Main"})
    entry = await create_doc(
        app,
        STOCK_ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": "100", "target_warehouse": warehouse["id"]}],
        },
    )
    assert (await submit_doc(app, STOCK_ENTRY, entry)).status_code == 200
    return {"customer": customer, "item": item, "warehouse": warehouse}


async def _sales_order(app: Any, masters: dict[str, Any], qty: str = "10") -> dict[str, Any]:
    order = await create_doc(
        app,
        SALES_ORDER,
        {
            "customer": masters["customer"]["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": masters["item"]["id"], "qty": qty, "rate": "50"}],
        },
    )
    submitted = await submit_doc(app, SALES_ORDER, order)
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def _delivery(app: Any, masters: dict[str, Any], order: dict[str, Any]) -> dict[str, Any]:
    made = await api_request(
        app,
        "POST",
        f"/api/v1/sales/orders/{order['id']}/make-delivery",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert made.status_code == 201, made.text
    note = await api_request(app, "GET", f"/api/v1/resource/{DELIVERY}/{made.json()['id']}")
    assert note.status_code == 200, note.text
    submitted = await submit_doc(app, DELIVERY, note.json())
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def _sales_invoice(
    app: Any,
    masters: dict[str, Any],
    *,
    qty: str,
    header: dict[str, Any],
    line: dict[str, Any],
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "customer": "ACME",
        "posting_date": "2026-02-10",
        "lines": [
            {
                "item": "OB widget",
                "item_id": masters["item"]["id"],
                "qty": qty,
                "rate": "50",
                **line,
            }
        ],
        **header,
    }
    return await create_doc(app, SALES_INVOICE, values)


async def _purchase_masters(app: Any) -> dict[str, Any]:
    supplier = await create_doc(app, SUPPLIER, {"supplier_name": "OB Supply"})
    item = await create_doc(app, ITEM, {"item_code": "OB-P", "item_name": "OB part"})
    warehouse = await create_doc(app, WAREHOUSE, {"warehouse_name": "OB Store"})
    return {"supplier": supplier, "item": item, "warehouse": warehouse}


async def _purchase_order(app: Any, masters: dict[str, Any], qty: str = "10") -> dict[str, Any]:
    order = await create_doc(
        app,
        PURCHASE_ORDER,
        {
            "supplier": masters["supplier"]["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": masters["item"]["id"], "qty": qty, "rate": "30"}],
        },
    )
    pending = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PURCHASE_ORDER}/{order['id']}/actions/Submit for Approval",
        json={"version": order["version"]},
    )
    assert pending.status_code == 200, pending.text
    approved = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PURCHASE_ORDER}/{order['id']}/actions/Approve",
        json={"version": pending.json()["version"]},
    )
    assert approved.status_code == 200, approved.text
    return approved.json()


async def _receipt(app: Any, masters: dict[str, Any], order: dict[str, Any]) -> dict[str, Any]:
    made = await api_request(
        app,
        "POST",
        f"/api/v1/purchasing/orders/{order['id']}/make-receipt",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert made.status_code == 201, made.text
    receipt = await api_request(
        app, "GET", f"/api/v1/resource/{RECEIPT}/{made.json()['receipt']['id']}"
    )
    assert receipt.status_code == 200, receipt.text
    submitted = await submit_doc(app, RECEIPT, receipt.json())
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def _purchase_invoice(
    app: Any,
    masters: dict[str, Any],
    *,
    qty: str,
    header: dict[str, Any],
    line: dict[str, Any],
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "supplier": "OB Supply",
        "posting_date": "2026-02-10",
        "lines": [
            {
                "item": "OB part",
                "item_id": masters["item"]["id"],
                "qty": qty,
                "rate": "30",
                **line,
            }
        ],
        **header,
    }
    return await create_doc(app, PURCHASE_INVOICE, values)


async def test_delivery_only_line_is_capped_by_its_order(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters)
    note = await _delivery(app, masters, order)
    order_line = order["lines"][0]
    delivery_line = note["lines"][0]

    # Only the delivery link: the order line is derived server-side.
    delivery_only = await _sales_invoice(
        app,
        masters,
        qty="10",
        header={"delivery_note": note["id"]},
        line={"delivery_note_line": delivery_line["id"]},
    )
    submitted = await submit_doc(app, SALES_INVOICE, delivery_only)
    assert submitted.status_code == 200, submitted.text

    # The order is now fully billed through the delivery-only line.
    assert (
        await api_request(
            app, "POST", f"/api/v1/invoicing/sales-orders/{order['id']}/make-invoice", json={}
        )
    ).status_code == 409
    extra = await _sales_invoice(
        app,
        masters,
        qty="1",
        header={"sales_order": order["id"]},
        line={"sales_order_line": order_line["id"]},
    )
    refused = await submit_doc(app, SALES_INVOICE, extra)
    assert refused.status_code == 400, refused.text
    assert "over-bills the sales order line" in refused.text


async def test_order_first_blocks_a_delivery_only_line(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters)
    note = await _delivery(app, masters, order)

    order_only = await _sales_invoice(
        app,
        masters,
        qty="10",
        header={"sales_order": order["id"]},
        line={"sales_order_line": order["lines"][0]["id"]},
    )
    assert (await submit_doc(app, SALES_INVOICE, order_only)).status_code == 200

    delivery_only = await _sales_invoice(
        app,
        masters,
        qty="10",
        header={"delivery_note": note["id"]},
        line={"delivery_note_line": note["lines"][0]["id"]},
    )
    refused = await submit_doc(app, SALES_INVOICE, delivery_only)
    assert refused.status_code == 400, refused.text
    assert "over-bills the sales order line" in refused.text


async def test_receipt_only_line_is_capped_by_its_order(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _purchase_masters(app)
    order = await _purchase_order(app, masters)
    receipt = await _receipt(app, masters, order)

    receipt_only = await _purchase_invoice(
        app,
        masters,
        qty="10",
        header={"purchase_receipt": receipt["id"]},
        line={"purchase_receipt_line": receipt["lines"][0]["id"]},
    )
    submitted = await submit_doc(app, PURCHASE_INVOICE, receipt_only)
    assert submitted.status_code == 200, submitted.text
    assert (
        await api_request(
            app,
            "POST",
            f"/api/v1/invoicing/purchase-orders/{order['id']}/make-invoice",
            json={},
        )
    ).status_code == 409
    extra = await _purchase_invoice(
        app,
        masters,
        qty="1",
        header={"purchase_order": order["id"]},
        line={"purchase_order_line": order["lines"][0]["id"]},
    )
    refused = await submit_doc(app, PURCHASE_INVOICE, extra)
    assert refused.status_code == 400, refused.text
    assert "over-bills the purchase order line" in refused.text


async def test_order_first_blocks_a_receipt_only_line(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _purchase_masters(app)
    order = await _purchase_order(app, masters)
    receipt = await _receipt(app, masters, order)
    order_only = await _purchase_invoice(
        app,
        masters,
        qty="10",
        header={"purchase_order": order["id"]},
        line={"purchase_order_line": order["lines"][0]["id"]},
    )
    assert (await submit_doc(app, PURCHASE_INVOICE, order_only)).status_code == 200
    receipt_only = await _purchase_invoice(
        app,
        masters,
        qty="10",
        header={"purchase_receipt": receipt["id"]},
        line={"purchase_receipt_line": receipt["lines"][0]["id"]},
    )
    refused = await submit_doc(app, PURCHASE_INVOICE, receipt_only)
    assert refused.status_code == 400, refused.text
    assert "over-bills the purchase order line" in refused.text


async def test_partial_delivery_conversion_leaves_the_rest_open(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters)
    note = await _delivery(app, masters, order)
    partial = await api_request(
        app,
        "POST",
        f"/api/v1/invoicing/delivery-notes/{note['id']}/make-invoice",
        json={"lines": [{"line": note["lines"][0]["id"], "qty": "4"}]},
    )
    assert partial.status_code == 201, partial.text
    invoice = await api_request(
        app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{partial.json()['invoice']['id']}"
    )
    assert invoice.json()["lines"][0]["qty"] == "4"
    assert (await submit_doc(app, SALES_INVOICE, invoice.json())).status_code == 200

    rest = await api_request(
        app, "POST", f"/api/v1/invoicing/sales-orders/{order['id']}/make-invoice", json={}
    )
    assert rest.status_code == 201, rest.text
    rest_doc = await api_request(
        app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{rest.json()['invoice']['id']}"
    )
    assert rest_doc.json()["lines"][0]["qty"] == "6"
    assert (await submit_doc(app, SALES_INVOICE, rest_doc.json())).status_code == 200
    assert (
        await api_request(
            app,
            "POST",
            f"/api/v1/invoicing/delivery-notes/{note['id']}/make-invoice",
            json={},
        )
    ).status_code == 409


async def test_partial_receipt_conversion_leaves_the_rest_open(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _purchase_masters(app)
    order = await _purchase_order(app, masters)
    receipt = await _receipt(app, masters, order)
    partial = await api_request(
        app,
        "POST",
        f"/api/v1/invoicing/purchase-receipts/{receipt['id']}/make-invoice",
        json={"lines": [{"line": receipt["lines"][0]["id"], "qty": "4"}]},
    )
    assert partial.status_code == 201, partial.text
    invoice = await api_request(
        app, "GET", f"/api/v1/resource/{PURCHASE_INVOICE}/{partial.json()['invoice']['id']}"
    )
    assert invoice.json()["lines"][0]["qty"] == "4"
    assert (await submit_doc(app, PURCHASE_INVOICE, invoice.json())).status_code == 200

    rest = await api_request(
        app,
        "POST",
        f"/api/v1/invoicing/purchase-orders/{order['id']}/make-invoice",
        json={},
    )
    assert rest.status_code == 201, rest.text
    rest_doc = await api_request(
        app, "GET", f"/api/v1/resource/{PURCHASE_INVOICE}/{rest.json()['invoice']['id']}"
    )
    assert rest_doc.json()["lines"][0]["qty"] == "6"
    assert (await submit_doc(app, PURCHASE_INVOICE, rest_doc.json())).status_code == 200
    assert (
        await api_request(
            app,
            "POST",
            f"/api/v1/invoicing/purchase-receipts/{receipt['id']}/make-invoice",
            json={},
        )
    ).status_code == 409
