"""Sales invoice conversions from orders and deliveries (issue #60).

End-to-end through the real API: a submitted sales order and a
submitted delivery note become invoice drafts with the party, item,
quantity, rate and tax prefilled; partial invoices bill a subset; a
fully billed source answers 409; and over-billing a source line is
refused at submit even when a hand-built draft names the line. Billed
quantities count drafts and submitted invoices, so nothing is invoiced
twice.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
STOCK_ENTRY = "inventory.StockEntry"

MAKE_FROM_ORDER = "/api/v1/invoicing/sales-orders/{id}/make-invoice"
MAKE_FROM_DELIVERY = "/api/v1/invoicing/delivery-notes/{id}/make-invoice"


async def _masters(app: Any, tag: str = "ACME") -> dict[str, Any]:
    customer = await create_doc(app, CUSTOMER, {"customer_name": tag})
    item = await create_doc(app, ITEM, {"item_code": f"{tag}-W", "item_name": f"{tag} widget"})
    warehouse = await create_doc(app, WAREHOUSE, {"warehouse_name": f"{tag} Main"})
    entry = await create_doc(
        app,
        STOCK_ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "item": item["id"],
                    "qty": "100",
                    "target_warehouse": warehouse["id"],
                }
            ],
        },
    )
    submitted = await submit_doc(app, STOCK_ENTRY, entry)
    assert submitted.status_code == 200, submitted.text
    return {"customer": customer, "item": item, "warehouse": warehouse}


async def _order(
    app: Any, masters: dict[str, Any], *, qty: str = "10", rate: str = "100"
) -> dict[str, Any]:
    order = await create_doc(
        app,
        ORDER,
        {
            "customer": masters["customer"]["id"],
            "order_date": "2026-02-01",
            "currency_code": "USD",
            "lines": [{"item": masters["item"]["id"], "qty": qty, "rate": rate}],
        },
    )
    submitted = await submit_doc(app, ORDER, order)
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def _make_from_order(app: Any, order_id: str, body: dict[str, Any] | None = None) -> Any:
    return await api_request(
        app,
        "POST",
        MAKE_FROM_ORDER.format(id=order_id),
        json=body or {},
    )


async def test_invoice_from_order_bills_every_open_quantity(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _masters(app)
    order = await _order(app, masters)

    response = await _make_from_order(app, order["id"])
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["source"]["id"] == order["id"]
    invoice = body["invoice"]
    created = await api_request(app, "GET", f"/api/v1/resource/{INVOICE}/{invoice['id']}")
    assert created.status_code == 200, created.text
    document = created.json()
    assert document["customer"] == "ACME"
    assert document["sales_order"] == order["id"]
    assert document["source_reference"] == order["name"]
    assert document["grand_total"] == "1000.00"
    assert document["lines"][0]["qty"] == "10"
    assert document["lines"][0]["rate"] == "100"
    assert document["lines"][0]["item"] == "ACME widget"
    assert document["lines"][0]["item_id"] == masters["item"]["id"]
    assert document["lines"][0]["sales_order_line"] == order["lines"][0]["id"]

    submitted = await submit_doc(app, INVOICE, document)
    assert submitted.status_code == 200, submitted.text
    completely = await _make_from_order(app, order["id"])
    assert completely.status_code == 409, completely.text


async def test_partial_invoices_and_cancelled_invoices_free_quantities(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _masters(app)
    order = await _order(app, masters)
    line_id = order["lines"][0]["id"]

    first = await _make_from_order(app, order["id"], {"lines": [{"line": line_id, "qty": "4"}]})
    assert first.status_code == 201, first.text
    first_doc = (
        await api_request(app, "GET", f"/api/v1/resource/{INVOICE}/{first.json()['invoice']['id']}")
    ).json()
    assert first_doc["lines"][0]["qty"] == "4"

    # Another draft cannot over-bill the remainder (6 is left, 7 is refused).
    over = await _make_from_order(app, order["id"], {"lines": [{"line": line_id, "qty": "7"}]})
    assert over.status_code == 400, over.text

    second = await _make_from_order(app, order["id"], {"lines": [{"line": line_id, "qty": "6"}]})
    assert second.status_code == 201, second.text
    second_doc = (
        await api_request(
            app, "GET", f"/api/v1/resource/{INVOICE}/{second.json()['invoice']['id']}"
        )
    ).json()
    assert second_doc["grand_total"] == "600.00"
    assert (await _make_from_order(app, order["id"])).status_code == 409

    # Cancelling the first invoice frees its four units: a new draft can
    # bill them, and the fully billed order still answers 409.
    submitted = await submit_doc(app, INVOICE, first_doc)
    assert submitted.status_code == 200, submitted.text
    cancelled = await cancel_doc(app, INVOICE, submitted.json())
    assert cancelled.status_code == 200, cancelled.text
    third = await _make_from_order(app, order["id"], {"lines": [{"line": line_id, "qty": "4"}]})
    assert third.status_code == 201, third.text


async def test_submit_refuses_a_hand_built_over_billing_draft(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _masters(app)
    order = await _order(app, masters)
    line_id = order["lines"][0]["id"]

    draft = await create_doc(
        app,
        INVOICE,
        {
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "sales_order": order["id"],
            "currency_code": "USD",
            "lines": [
                {
                    "item": "ACME widget",
                    "item_id": masters["item"]["id"],
                    "qty": "11",
                    "rate": "100",
                    "sales_order_line": line_id,
                }
            ],
        },
    )
    response = await submit_doc(app, INVOICE, draft)
    assert response.status_code == 400, response.text
    assert "over-bills the sales order line" in response.text
    # Nothing posted.
    admin = await connect_admin()
    try:
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
                sales_tenant["tenant_id"],
                UUID(draft["id"]),
            )
            == 0
        )
    finally:
        await admin.close()


async def test_invoice_from_delivery_bills_the_shipped_quantity(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _masters(app)
    order = await _order(app, masters, qty="5", rate="40")
    delivery = await api_request(
        app,
        "POST",
        f"/api/v1/sales/orders/{order['id']}/make-delivery",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert delivery.status_code == 201, delivery.text
    note_id = delivery.json()["id"]
    note = await api_request(app, "GET", f"/api/v1/resource/{DELIVERY}/{note_id}")
    assert note.status_code == 200, note.text
    submitted = await submit_doc(app, DELIVERY, note.json())
    assert submitted.status_code == 200, submitted.text

    response = await api_request(app, "POST", MAKE_FROM_DELIVERY.format(id=note_id), json={})
    assert response.status_code == 201, response.text
    invoice = (
        await api_request(
            app, "GET", f"/api/v1/resource/{INVOICE}/{response.json()['invoice']['id']}"
        )
    ).json()
    assert invoice["delivery_note"] == note_id
    assert invoice["sales_order"] == order["id"]
    assert invoice["grand_total"] == "200.00"
    assert invoice["lines"][0]["qty"] == "5"
    assert invoice["lines"][0]["delivery_note_line"] == submitted.json()["lines"][0]["id"]
    assert invoice["lines"][0]["sales_order_line"] == order["lines"][0]["id"]

    submitted_invoice = await submit_doc(app, INVOICE, invoice)
    assert submitted_invoice.status_code == 200, submitted_invoice.text
    # Both the delivery and its order line are now fully billed.
    assert (
        await api_request(app, "POST", MAKE_FROM_DELIVERY.format(id=note_id), json={})
    ).status_code == 409
    assert (await _make_from_order(app, order["id"])).status_code == 409


async def test_conversion_requires_a_submitted_source(sales_tenant: dict[str, Any]) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _masters(app)
    draft = await create_doc(
        app,
        ORDER,
        {
            "customer": masters["customer"]["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": masters["item"]["id"], "qty": "1", "rate": "10"}],
        },
    )
    response = await _make_from_order(app, draft["id"])
    assert response.status_code == 400, response.text
    assert "not submitted" in response.text


async def test_sales_module_disabled_still_allows_manual_invoices(
    invoicing_tenants: dict[str, Any],
) -> None:
    """Without Sales there are no conversions; manual invoices still post."""
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    response = await api_request(
        app,
        "POST",
        MAKE_FROM_ORDER.format(id="00000000-0000-7000-8000-000000000000"),
        json={},
    )
    assert response.status_code == 400, response.text
    assert "sales" in response.text.lower()

    invoice = await create_doc(
        app,
        INVOICE,
        {
            "customer": "Walk-in",
            "posting_date": "2026-02-10",
            "lines": [{"item": "Consulting", "qty": "1", "rate": "75"}],
        },
    )
    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    entries = await admin_entries(tenants["tenant_id"], UUID(invoice["id"]))
    assert len(entries) == 2
    debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
    credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
    assert debit == credit == Decimal("75.00")


async def admin_entries(tenant_id: UUID, invoice_id: UUID) -> list[dict[str, Any]]:
    admin = await connect_admin()
    try:
        rows = await admin.fetch(
            "SELECT debit, credit FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_entity = $2 AND source_id = $3",
            tenant_id,
            INVOICE,
            invoice_id,
        )
    finally:
        await admin.close()
    return [dict(row) for row in rows]


async def _use_hu_provider(app: Any) -> None:
    read = await api_request(app, "GET", "/api/v1/settings/core.TaxSettings")
    patched = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/core.TaxSettings",
        json={"version": read.json()["version"], "provider": "hu"},
    )
    assert patched.status_code == 200, patched.text


async def test_hu_converted_order_uses_the_country_pack_rate(
    hu_sales_tenant: dict[str, Any],
) -> None:
    app = app_for(hu_sales_tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hu_provider(app)
    masters = await _masters(app, tag="HU")
    order = await _order(app, masters)
    response = await _make_from_order(app, order["id"])
    assert response.status_code == 201, response.text
    document = (
        await api_request(
            app, "GET", f"/api/v1/resource/{INVOICE}/{response.json()['invoice']['id']}"
        )
    ).json()
    assert document["tax_total"] == "270.00"
    assert document["grand_total"] == "1270.00"
    assert document["lines"][0]["tax_rate"] is None
    assert document["tax_breakdown"][0]["tax_code"] == "HU-27"
    assert document["tax_breakdown"][0]["rate"] == "27"
    submitted = await submit_doc(app, INVOICE, document)
    assert submitted.status_code == 200, submitted.text


async def test_simple_conversion_still_omits_a_zero_source_rate(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _masters(app, tag="SIMPLE")
    order = await _order(app, masters)
    response = await _make_from_order(app, order["id"])
    assert response.status_code == 201, response.text
    document = (
        await api_request(
            app, "GET", f"/api/v1/resource/{INVOICE}/{response.json()['invoice']['id']}"
        )
    ).json()
    assert document["tax_total"] == "0.00"
    assert document["lines"][0]["tax_rate"] is None


async def test_legacy_zero_without_category_is_recomputed_but_real_zero_override_stays(
    hu_sales_tenant: dict[str, Any],
) -> None:
    app = app_for(hu_sales_tenant["users"]["admin"], ("Tenant Admin",))
    await _use_hu_provider(app)
    legacy = await create_doc(
        app,
        INVOICE,
        {
            "customer": "ACME",
            "posting_date": "2026-06-01",
            "lines": [{"item": "Legacy", "qty": "1", "rate": "1000", "tax_rate": "0"}],
        },
    )
    assert legacy["tax_total"] == "270.00"

    explicit = await create_doc(
        app,
        INVOICE,
        {
            "customer": "ACME",
            "posting_date": "2026-06-01",
            "lines": [
                {
                    "item": "Zero override",
                    "qty": "1",
                    "rate": "1000",
                    "tax_category": "standard",
                    "tax_rate": "0",
                }
            ],
        },
    )
    assert explicit["tax_total"] == "0.00"
    assert explicit["tax_breakdown"][0]["rate"] == "0"
