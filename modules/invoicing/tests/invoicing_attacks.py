"""Attacks on the invoicing routes and documents (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from accounting_attacks import chart
from crm_attacks import customer
from isolation_kit import Attack, Call, Company, NoIds, Prepare, Prepared, Submittable
from purchasing_attacks import approved_order, receipt
from sales_attacks import delivery, submitted_order

API = "/api/v1/invoicing"
SALES_INVOICE = "invoicing.SalesInvoice"
PURCHASE_INVOICE = "invoicing.PurchaseInvoice"


async def _invoice(c: Company, entity: str) -> dict[str, Any]:
    await c.once(chart)  # submitting posts to these accounts
    party = "customer" if entity == SALES_INVOICE else "supplier"
    return await c.create(
        entity,
        {
            party: c.unique("party-"),
            "posting_date": "2026-03-10",
            "currency_code": "USD",
            "lines": [{"item": "Service", "qty": "1", "rate": "100"}],
        },
    )


async def sales_invoice(c: Company) -> dict[str, Any]:
    return await _invoice(c, SALES_INVOICE)


async def purchase_invoice(c: Company) -> dict[str, Any]:
    return await _invoice(c, PURCHASE_INVOICE)


async def _submitted_receipt(c: Company) -> dict[str, Any]:
    return await c.act("purchasing.PurchaseReceipt", await receipt(c), "submit")


async def _submitted_delivery(c: Company) -> dict[str, Any]:
    return await c.act("sales.DeliveryNote", await delivery(c), "submit")


def _convert(source: Prepare | Any, name: str) -> Prepare:
    """Bill one line of a posted source document."""

    async def prepare(c: Company) -> Prepared:
        await c.once(chart)
        document = await source(c)
        return Prepared(
            ids={"source": document["id"], "line": document["lines"][0]["id"]},
            call=lambda i: Call(
                path={name: i["source"]}, json={"lines": [{"line": i["line"], "qty": "1"}]}
            ),
        )

    return prepare


async def _base_currency(c: Company) -> Prepared:
    await c.act(SALES_INVOICE, await sales_invoice(c), "submit")
    return Prepared(call=lambda _i: Call())


async def _hints(c: Company) -> Prepared:
    """A draft for a customer record: its hints read the customer and the address."""
    made = await customer(c)
    draft = await c.create(
        SALES_INVOICE,
        {
            "customer": made["customer_name"],
            "customer_id": made["id"],
            "posting_date": "2026-03-10",
            "lines": [{"item": "Service", "qty": "1", "rate": "100"}],
        },
    )
    return Prepared(
        ids={"invoice": draft["id"]}, call=lambda i: Call(path={"invoice_id": i["invoice"]})
    )


async def _billing_details(c: Company) -> Prepared:
    made = await customer(c)
    await c.create(
        "crm.Address",
        {
            "customer": made["id"],
            "kind": "Billing",
            "address_line1": c.unique("street-"),
            "city": c.unique("city-"),
        },
    )
    return Prepared(
        ids={"customer": made["id"]}, call=lambda i: Call(path={"customer_id": i["customer"]})
    )


ROUTES = [
    NoIds(f"GET {API}/base-currency", "the company's one setting", _base_currency),
    Attack(f"GET {API}/sales-invoices/{{invoice_id}}/hints", _hints),
    Attack(f"GET {API}/customers/{{customer_id}}/billing-details", _billing_details),
    Attack(
        f"POST {API}/sales-orders/{{order_id}}/make-invoice",
        _convert(submitted_order, "order_id"),
    ),
    Attack(
        f"POST {API}/delivery-notes/{{note_id}}/make-invoice",
        _convert(_submitted_delivery, "note_id"),
    ),
    Attack(
        f"POST {API}/purchase-orders/{{order_id}}/make-invoice",
        _convert(approved_order, "order_id"),
    ),
    Attack(
        f"POST {API}/purchase-receipts/{{receipt_id}}/make-invoice",
        _convert(_submitted_receipt, "receipt_id"),
    ),
]

DOCUMENTS = [
    Submittable(SALES_INVOICE, sales_invoice),
    Submittable(PURCHASE_INVOICE, purchase_invoice),
]
