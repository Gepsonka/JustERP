"""Purchase invoice conversions from orders and receipts (issue #60).

A submitted (approved) purchase order and a submitted purchase receipt
become invoice drafts with the supplier, item, quantity, rate and tax
prefilled. Partial invoices bill a subset, a fully billed source answers
409, and over-billing is refused at submit. Receipt conversion caps by
the receipt line and its order line, so invoicing the order first also
closes the receipt's remaining quantity.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    create_doc,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.PurchaseInvoice"
ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"
SUPPLIER = "purchasing.Supplier"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"

MAKE_FROM_ORDER = "/api/v1/invoicing/purchase-orders/{id}/make-invoice"
MAKE_FROM_RECEIPT = "/api/v1/invoicing/purchase-receipts/{id}/make-invoice"
MAKE_RECEIPT = "/api/v1/purchasing/orders/{id}/make-receipt"


async def _masters(app: Any) -> dict[str, Any]:
    supplier = await create_doc(app, SUPPLIER, {"supplier_name": "ACME Supply"})
    item = await create_doc(app, ITEM, {"item_code": "P-W", "item_name": "Purchase widget"})
    warehouse = await create_doc(app, WAREHOUSE, {"warehouse_name": "Purchase Main"})
    return {"supplier": supplier, "item": item, "warehouse": warehouse}


async def _approved_order(
    app: Any, masters: dict[str, Any], *, qty: str = "10", rate: str = "30"
) -> dict[str, Any]:
    order = await create_doc(
        app,
        ORDER,
        {
            "supplier": masters["supplier"]["id"],
            "order_date": "2026-02-01",
            "currency_code": "USD",
            "lines": [
                {
                    "item": masters["item"]["id"],
                    "qty": qty,
                    "rate": rate,
                    "tax_rate": "10",
                }
            ],
        },
    )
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


async def _invoice_doc(app: Any, response: Any) -> dict[str, Any]:
    assert response.status_code == 201, response.text
    document = await api_request(
        app, "GET", f"/api/v1/resource/{INVOICE}/{response.json()['invoice']['id']}"
    )
    assert document.status_code == 200, document.text
    return document.json()


async def test_invoice_from_purchase_order_bills_and_marks_paid_status(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _masters(app)
    order = await _approved_order(app, masters)

    response = await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    invoice = await _invoice_doc(app, response)
    assert invoice["supplier"] == "ACME Supply"
    assert invoice["purchase_order"] == order["id"]
    assert invoice["source_reference"] == order["name"]
    assert invoice["subtotal"] == "300.00"
    assert invoice["tax_total"] == "30.00"
    assert invoice["grand_total"] == "330.00"
    assert invoice["lines"][0]["qty"] == "10"
    assert invoice["lines"][0]["item"] == "Purchase widget"
    assert invoice["lines"][0]["purchase_order_line"] == order["lines"][0]["id"]

    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "Unpaid"
    assert (
        await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    ).status_code == 409


async def test_purchase_partial_invoices(purchasing_tenant: dict[str, Any]) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _masters(app)
    order = await _approved_order(app, masters)
    line_id = order["lines"][0]["id"]

    first = await api_request(
        app,
        "POST",
        MAKE_FROM_ORDER.format(id=order["id"]),
        json={"lines": [{"line": line_id, "qty": "4"}]},
    )
    invoice = await _invoice_doc(app, first)
    assert invoice["lines"][0]["qty"] == "4"
    over = await api_request(
        app,
        "POST",
        MAKE_FROM_ORDER.format(id=order["id"]),
        json={"lines": [{"line": line_id, "qty": "7"}]},
    )
    assert over.status_code == 400, over.text
    second = await api_request(
        app,
        "POST",
        MAKE_FROM_ORDER.format(id=order["id"]),
        json={"lines": [{"line": line_id, "qty": "6"}]},
    )
    assert (await _invoice_doc(app, second))["grand_total"] == "198.00"
    assert (
        await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    ).status_code == 409


async def test_invoice_from_purchase_receipt_caps_by_receipt_and_order(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _masters(app)
    order = await _approved_order(app, masters, qty="5", rate="20")
    receipt = await api_request(
        app,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert receipt.status_code == 201, receipt.text
    receipt_id = receipt.json()["receipt"]["id"]
    receipt_doc = await api_request(app, "GET", f"/api/v1/resource/{RECEIPT}/{receipt_id}")
    assert receipt_doc.status_code == 200, receipt_doc.text
    submitted_receipt = await submit_doc(app, RECEIPT, receipt_doc.json())
    assert submitted_receipt.status_code == 200, submitted_receipt.text

    response = await api_request(app, "POST", MAKE_FROM_RECEIPT.format(id=receipt_id), json={})
    invoice = await _invoice_doc(app, response)
    assert invoice["purchase_receipt"] == receipt_id
    assert invoice["purchase_order"] == order["id"]
    assert invoice["lines"][0]["qty"] == "5"
    assert (
        invoice["lines"][0]["purchase_receipt_line"] == submitted_receipt.json()["lines"][0]["id"]
    )
    assert invoice["lines"][0]["purchase_order_line"] == order["lines"][0]["id"]
    assert invoice["grand_total"] == "110.00"
    submitted_invoice = await submit_doc(app, INVOICE, invoice)
    assert submitted_invoice.status_code == 200, submitted_invoice.text
    assert (
        await api_request(app, "POST", MAKE_FROM_RECEIPT.format(id=receipt_id), json={})
    ).status_code == 409
    assert (
        await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    ).status_code == 409


async def test_purchasing_module_disabled_still_allows_manual_invoices(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    response = await api_request(
        app,
        "POST",
        MAKE_FROM_ORDER.format(id="00000000-0000-7000-8000-000000000000"),
        json={},
    )
    assert response.status_code == 400, response.text
    assert "purchasing" in response.text.lower()
    invoice = await create_doc(
        app,
        INVOICE,
        {
            "supplier": "Walk-in supply",
            "posting_date": "2026-02-10",
            "lines": [{"item": "Rent", "qty": "1", "rate": "800"}],
        },
    )
    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text


async def test_submit_refuses_a_hand_built_over_billing_purchase_draft(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _masters(app)
    order = await _approved_order(app, masters)
    draft = await create_doc(
        app,
        INVOICE,
        {
            "supplier": "ACME Supply",
            "posting_date": "2026-02-10",
            "purchase_order": order["id"],
            "lines": [
                {
                    "item": "Purchase widget",
                    "item_id": order["lines"][0]["item"],
                    "qty": "11",
                    "rate": "30",
                    "purchase_order_line": order["lines"][0]["id"],
                }
            ],
        },
    )
    response = await submit_doc(app, INVOICE, draft)
    assert response.status_code == 400, response.text
    assert "over-bills the purchase order line" in response.text


async def test_cancelling_a_purchase_invoice_frees_the_quantity(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _masters(app)
    order = await _approved_order(app, masters)
    made = await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    invoice = await _invoice_doc(app, made)
    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    assert (
        await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    ).status_code == 409
    cancelled = await cancel_doc(app, INVOICE, submitted.json())
    assert cancelled.status_code == 200, cancelled.text
    again = await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    assert again.status_code == 201, again.text


async def test_purchase_order_invoice_blocks_the_receipt_conversion(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    masters = await _masters(app)
    order = await _approved_order(app, masters, qty="5", rate="20")
    made = await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    invoice = await _invoice_doc(app, made)
    assert (await submit_doc(app, INVOICE, invoice)).status_code == 200

    receipt = await api_request(
        app,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert receipt.status_code == 201, receipt.text
    receipt_id = receipt.json()["receipt"]["id"]
    receipt_doc = await api_request(app, "GET", f"/api/v1/resource/{RECEIPT}/{receipt_id}")
    assert (await submit_doc(app, RECEIPT, receipt_doc.json())).status_code == 200
    blocked = await api_request(app, "POST", MAKE_FROM_RECEIPT.format(id=receipt_id), json={})
    assert blocked.status_code == 409, blocked.text


async def test_hu_purchase_order_conversion_uses_the_country_pack_rate(
    hu_purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(
        hu_purchasing_tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )
    read = await api_request(app, "GET", "/api/v1/settings/core.TaxSettings")
    patched = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/core.TaxSettings",
        json={"version": read.json()["version"], "provider": "hu"},
    )
    assert patched.status_code == 200, patched.text
    masters = await _masters(app)
    order = await create_doc(
        app,
        ORDER,
        {
            "supplier": masters["supplier"]["id"],
            "order_date": "2026-02-01",
            "currency_code": "USD",
            "lines": [
                {"item": masters["item"]["id"], "qty": "10", "rate": "100"},
            ],
        },
    )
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
    response = await api_request(app, "POST", MAKE_FROM_ORDER.format(id=order["id"]), json={})
    invoice = await _invoice_doc(app, response)
    assert invoice["tax_total"] == "270.00"
    assert invoice["lines"][0]["tax_rate"] is None
    assert invoice["tax_breakdown"][0]["tax_code"] == "HU-27"
    assert invoice["tax_breakdown"][0]["rate"] == "27"
