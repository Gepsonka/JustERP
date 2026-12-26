"""Every conversion bills exactly what its source says (issue #440).

Through the real API: orders with discounts, several tax rates and amounts
that round awkwardly, in currencies with zero, two and three decimals. A
full conversion has the totals of its source; partial ones, on whatever
path and in whatever order, add up to it.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    fetch_gl,
    patch_doc,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES_INVOICE = "invoicing.SalesInvoice"
PURCHASE_INVOICE = "invoicing.PurchaseInvoice"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PURCHASE_ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"

TOTALS = ("subtotal", "discount_total", "tax_total", "grand_total")
PURCHASE_TOTALS = ("subtotal", "tax_total", "grand_total")
CURRENCIES = ("USD", "JPY", "KWD")

#: qty, rate, discount %, tax %. The first line is the ticket's.
LINES = (
    ("3", "40", "10", "27"),
    ("3", "33.335", "0", "27"),
    ("7", "19.995", "12.5", "5"),
    ("9", "1.115", "33.33", "18"),
    ("2.5", "99.99", "7.25", "27"),
    ("30", "0.335", "0", "0"),
)
#: How each of those lines is billed in three parts.
PARTS = (
    ("1", "1", "1"),
    ("1", "1", "1"),
    ("2", "4", "1"),
    ("5", "1", "3"),
    ("0.7", "0.9", "0.9"),
    ("1", "11", "18"),
)

UPGRADE_NOTES = Path(__file__).parents[3] / "apps/docs/public/administration/invoicing.md"


def _app(tenant: Mapping[str, Any]) -> Any:
    return app_for(
        tenant["users"]["admin"],
        ("Tenant Admin", "Purchase User", "Purchase Manager", "Director"),
    )


async def _get(app: Any, entity: str, document_id: str) -> dict[str, Any]:
    response = await api_request(app, "GET", f"/api/v1/resource/{entity}/{document_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def _submit(app: Any, entity: str, document: Mapping[str, Any]) -> dict[str, Any]:
    response = await submit_doc(app, entity, dict(document))
    assert response.status_code == 200, response.text
    return response.json()


async def _items(app: Any, count: int) -> tuple[list[str], str]:
    """``count`` items in stock, and their warehouse."""
    warehouse = await create_doc(app, "inventory.Warehouse", {"warehouse_name": "Main"})
    items = [
        (
            await create_doc(
                app, "inventory.Item", {"item_code": f"W-{index}", "item_name": f"Widget {index}"}
            )
        )["id"]
        for index in range(count)
    ]
    entry = await create_doc(
        app,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-02-01",
            "lines": [
                {"item": item, "qty": "1000", "target_warehouse": warehouse["id"]} for item in items
            ],
        },
    )
    await _submit(app, "inventory.StockEntry", entry)
    return items, warehouse["id"]


async def _order(
    app: Any, lines: Sequence[tuple[str, str, str, str]] = LINES, *, currency: str = "USD"
) -> dict[str, Any]:
    """A submitted sales order; ``warehouse`` is where its items are."""
    items, warehouse = await _items(app, len(lines))
    customer = await create_doc(app, "crm.Customer", {"customer_name": "ACME"})
    order = await create_doc(
        app,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-02-01",
            "currency_code": currency,
            "lines": [
                {
                    "item": item,
                    "qty": qty,
                    "rate": rate,
                    "discount_percent": discount,
                    "tax_rate": tax,
                }
                for item, (qty, rate, discount, tax) in zip(items, lines, strict=True)
            ],
        },
    )
    return {**await _submit(app, ORDER, order), "warehouse": warehouse}


async def _purchase_order(app: Any, *, currency: str = "USD") -> dict[str, Any]:
    items, warehouse = await _items(app, len(LINES))
    supplier = await create_doc(app, "purchasing.Supplier", {"supplier_name": "ACME Supply"})
    order = await create_doc(
        app,
        PURCHASE_ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-02-01",
            "currency_code": currency,
            "lines": [
                {"item": item, "qty": qty, "rate": rate, "tax_rate": tax}
                for item, (qty, rate, _, tax) in zip(items, LINES, strict=True)
            ],
        },
    )
    for action in ("Submit for Approval", "Approve"):
        response = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{PURCHASE_ORDER}/{order['id']}/actions/{action}",
            json={"version": order["version"]},
        )
        assert response.status_code == 200, response.text
        order = response.json()
    return {**order, "warehouse": warehouse}


def _selection(document: Mapping[str, Any], part: int, key: str = "line") -> list[dict[str, str]]:
    return [
        {key: line["id"], "qty": parts[part]}
        for line, parts in zip(document["lines"], PARTS, strict=False)
    ]


async def _invoice(
    app: Any, source: str, source_id: str, lines: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    """Convert ``source`` (``sales-orders``, ...) and return the invoice."""
    response = await api_request(
        app,
        "POST",
        f"/api/v1/invoicing/{source}/{source_id}/make-invoice",
        json={} if lines is None else {"lines": lines},
    )
    assert response.status_code == 201, response.text
    entity = SALES_INVOICE if source in ("sales-orders", "delivery-notes") else PURCHASE_INVOICE
    return await _get(app, entity, response.json()["invoice"]["id"])


async def _deliver(app: Any, order: Mapping[str, Any], part: int | None = None) -> dict[str, Any]:
    response = await api_request(
        app,
        "POST",
        f"/api/v1/sales/orders/{order['id']}/make-delivery",
        json={
            "warehouse": order["warehouse"],
            **({} if part is None else {"lines": _selection(order, part, "sales_order_line")}),
        },
    )
    assert response.status_code == 201, response.text
    return await _submit(app, DELIVERY, response.json())


async def _receive(app: Any, order: Mapping[str, Any], part: int | None = None) -> dict[str, Any]:
    response = await api_request(
        app,
        "POST",
        f"/api/v1/purchasing/orders/{order['id']}/make-receipt",
        json={
            "warehouse": order["warehouse"],
            **({} if part is None else {"lines": _selection(order, part, "purchase_order_line")}),
        },
    )
    assert response.status_code == 201, response.text
    return await _submit(app, RECEIPT, await _get(app, RECEIPT, response.json()["receipt"]["id"]))


def _totals(document: Mapping[str, Any], names: Iterable[str] = TOTALS) -> dict[str, Decimal]:
    return {name: Decimal(document[name]) for name in names}


def _sum(
    documents: Sequence[Mapping[str, Any]], names: Sequence[str] = TOTALS
) -> dict[str, Decimal]:
    return {
        name: sum((Decimal(document[name]) for document in documents), Decimal(0)) for name in names
    }


async def _check_ledger(tenant: Mapping[str, Any], entity: str, invoice: Mapping[str, Any]) -> None:
    """The voucher balances, and its legs are the invoice's totals in base currency."""
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenant["tenant_id"], entity, UUID(invoice["id"]))
        names = {
            row["id"]: row["account_name"]
            for row in await admin.fetch(
                "SELECT id, account_name FROM accounting.account WHERE tenant_id = $1",
                tenant["tenant_id"],
            )
        }
    finally:
        await admin.close()
    booked: dict[str, Decimal] = {}
    for entry in entries:
        name = names[entry["account"]]
        booked[name] = booked.get(name, Decimal(0)) + entry["debit"] - entry["credit"]
    assert sum(booked.values()) == 0
    sales = entity == SALES_INVOICE
    party, net, tax = (
        ("Accounts Receivable", "Sales Income", "Tax Payable")
        if sales
        else ("Accounts Payable", "Office Expenses", "Tax Paid")
    )
    rate = Decimal(invoice["exchange_rate"])

    def base(amount: Decimal) -> Decimal:
        return (amount * rate).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")

    grand, tax_total = Decimal(invoice["grand_total"]), Decimal(invoice["tax_total"])
    assert abs(booked[party]) == base(grand)
    assert abs(booked[tax]) == base(tax_total)
    assert abs(booked[net]) == base(grand) - base(tax_total)
    if rate == 1:
        assert abs(booked[net]) == sum(Decimal(line["amount"]) for line in invoice["lines"])


def _check_arithmetic(invoice: Mapping[str, Any]) -> None:
    """What the customer reads on the invoice adds up."""
    lines = invoice["lines"]
    discounts = sum((Decimal(line.get("discount_amount") or 0) for line in lines), Decimal(0))
    amounts = sum((Decimal(line["amount"]) for line in lines), Decimal(0))
    taxes = sum((Decimal(line["tax_amount"]) for line in lines), Decimal(0))
    assert Decimal(invoice.get("discount_total") or 0) == discounts
    assert Decimal(invoice["subtotal"]) == amounts + discounts
    assert Decimal(invoice["tax_total"]) == taxes
    assert Decimal(invoice["grand_total"]) == amounts + taxes
    rows = invoice["tax_breakdown"]
    assert sum((Decimal(row["tax_amount"]) for row in rows), Decimal(0)) == taxes
    assert sum((Decimal(row["taxable_base"]) for row in rows), Decimal(0)) == amounts


async def test_the_invoice_shows_the_orders_discount(sales_tenant: dict[str, Any]) -> None:
    """The ticket: 3 x 40 less 10%, plus 27% tax, is 137.16 and not 152.40."""
    app = _app(sales_tenant)
    order = await _order(app, LINES[:1])
    invoice = await _submit(app, SALES_INVOICE, await _invoice(app, "sales-orders", order["id"]))

    assert _totals(invoice) == {
        "subtotal": Decimal("120.00"),
        "discount_total": Decimal("12.00"),
        "tax_total": Decimal("29.16"),
        "grand_total": Decimal("137.16"),
    }
    line = invoice["lines"][0]
    assert (line["qty"], line["rate"], line["discount_percent"]) == ("3", "40", "10")
    assert (line["discount_amount"], line["amount"]) == ("12.00", "108.00")
    assert line["tax_amount"] == "29.16"
    assert invoice["outstanding_amount"] == "137.16"
    await _check_ledger(sales_tenant, SALES_INVOICE, invoice)


@pytest.mark.parametrize("currency", CURRENCIES)
async def test_a_full_order_invoice_totals_the_order(
    fx_tenant: dict[str, Any], sales_tenant: dict[str, Any], currency: str
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, currency=currency)
    invoice = await _invoice(app, "sales-orders", order["id"])
    assert invoice["currency_code"] == currency
    assert _totals(invoice) == _totals(order)
    invoice = await _submit(app, SALES_INVOICE, invoice)
    assert _totals(invoice) == _totals(order)
    _check_arithmetic(invoice)
    await _check_ledger(sales_tenant, SALES_INVOICE, invoice)


@pytest.mark.parametrize("currency", CURRENCIES)
async def test_partial_order_invoices_add_up_to_the_order(
    fx_tenant: dict[str, Any], sales_tenant: dict[str, Any], currency: str
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, currency=currency)
    drafts = [
        await _invoice(app, "sales-orders", order["id"], _selection(order, part))
        for part in range(3)
    ]
    # Submitted in another order than drafted: each submit prices again.
    invoices = [await _submit(app, SALES_INVOICE, draft) for draft in reversed(drafts)]
    assert _sum(invoices) == _totals(order)
    for invoice in invoices:
        _check_arithmetic(invoice)
        await _check_ledger(sales_tenant, SALES_INVOICE, invoice)


@pytest.mark.parametrize("currency", CURRENCIES)
async def test_delivery_note_invoices_total_their_notes_and_the_order(
    fx_tenant: dict[str, Any], sales_tenant: dict[str, Any], currency: str
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, currency=currency)
    notes = [await _deliver(app, order, part) for part in range(3)]
    assert _sum(notes) == _totals(order)
    # Not in the order of the deliveries.
    for note in (notes[2], notes[0], notes[1]):
        invoice = await _submit(
            app, SALES_INVOICE, await _invoice(app, "delivery-notes", note["id"])
        )
        assert _totals(invoice) == _totals(note)
        _check_arithmetic(invoice)
        await _check_ledger(sales_tenant, SALES_INVOICE, invoice)


async def test_one_delivery_note_billed_in_parts(sales_tenant: dict[str, Any]) -> None:
    app = _app(sales_tenant)
    order = await _order(app)
    note = await _deliver(app, order)
    assert _totals(note) == _totals(order)
    parts = [
        await _submit(
            app,
            SALES_INVOICE,
            await _invoice(app, "delivery-notes", note["id"], _selection(note, part)),
        )
        for part in range(3)
    ]
    assert _sum(parts) == _totals(note)


async def test_order_and_delivery_invoices_together_add_up_to_the_order(
    sales_tenant: dict[str, Any],
) -> None:
    """Part of the order billed directly, the rest from two delivery notes."""
    app = _app(sales_tenant)
    order = await _order(app)
    direct = await _invoice(app, "sales-orders", order["id"], _selection(order, 0))
    invoices = [await _submit(app, SALES_INVOICE, direct)]
    for part in (1, 2):
        note = await _deliver(app, order, part)
        invoices.append(
            await _submit(app, SALES_INVOICE, await _invoice(app, "delivery-notes", note["id"]))
        )
    assert _sum(invoices) == _totals(order)


async def test_the_last_delivery_invoice_takes_what_is_left_of_the_order(
    sales_tenant: dict[str, Any],
) -> None:
    """2 x 33.335 billed directly leave 33.34, although the note says 33.33."""
    app = _app(sales_tenant)
    order = await _order(app, [("3", "33.335", "0", "0")])
    line = order["lines"][0]["id"]
    notes = [await _deliver(app, order, part) for part in range(3)]
    assert notes[1]["subtotal"] == "33.33"
    direct = await _invoice(app, "sales-orders", order["id"], [{"line": line, "qty": "2"}])
    last = await _invoice(app, "delivery-notes", notes[1]["id"])
    assert (direct["subtotal"], last["subtotal"]) == ("66.67", "33.34")


async def test_a_replaced_invoice_still_adds_up(sales_tenant: dict[str, Any]) -> None:
    """Cancel the first part and bill it again: the order's total, not a cent more."""
    app = _app(sales_tenant)
    order = await _order(app)
    invoices = [
        await _submit(
            app,
            SALES_INVOICE,
            await _invoice(app, "sales-orders", order["id"], _selection(order, part)),
        )
        for part in range(3)
    ]
    cancelled = await cancel_doc(app, SALES_INVOICE, invoices[0])
    assert cancelled.status_code == 200, cancelled.text
    invoices[0] = await _submit(
        app, SALES_INVOICE, await _invoice(app, "sales-orders", order["id"])
    )
    assert _sum(invoices) == _totals(order)


async def test_parts_drafted_at_once_add_up(sales_tenant: dict[str, Any]) -> None:
    app = _app(sales_tenant)
    order = await _order(app)
    drafts = await asyncio.gather(
        *(_invoice(app, "sales-orders", order["id"], _selection(order, part)) for part in range(3))
    )
    assert _sum(drafts) == _totals(order)


async def test_many_small_parts_do_not_drift(sales_tenant: dict[str, Any]) -> None:
    """0.335 a piece rounds up by half a cent every time; 10 pieces are 3.35."""
    app = _app(sales_tenant)
    order = await _order(app, [("10", "0.335", "0", "27")])
    line = order["lines"][0]["id"]
    parts = [
        await _submit(
            app,
            SALES_INVOICE,
            await _invoice(app, "sales-orders", order["id"], [{"line": line, "qty": "1"}]),
        )
        for _ in range(10)
    ]
    assert _sum(parts) == _totals(order)
    assert {part["subtotal"] for part in parts} <= {"0.33", "0.34"}


async def test_a_changed_price_is_billed_as_written(sales_tenant: dict[str, Any]) -> None:
    """The parts at the order's price do not make up for one at another price."""
    app = _app(sales_tenant)
    order = await _order(app, [("3", "33.335", "0", "27")])
    line = order["lines"][0]
    first = await _invoice(app, "sales-orders", order["id"], [{"line": line["id"], "qty": "1"}])
    [row] = first["lines"]
    changed = await patch_doc(
        app,
        SALES_INVOICE,
        first,
        {"lines": [{"id": row["id"], "rate": "20", "discount_percent": "50"}]},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["grand_total"] == "12.70"
    rest = await _invoice(app, "sales-orders", order["id"])
    # 2 x 33.335 = 66.67, tax 18.00.
    assert (rest["subtotal"], rest["tax_total"]) == ("66.67", "18.00")


async def test_a_changed_tax_rate_leaves_the_other_parts_alone(
    sales_tenant: dict[str, Any],
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, [("3", "33.335", "0", "27")])
    line = order["lines"][0]
    first = await _invoice(app, "sales-orders", order["id"], [{"line": line["id"], "qty": "1"}])
    changed = await patch_doc(
        app, SALES_INVOICE, first, {"lines": [{"id": first["lines"][0]["id"], "tax_rate": "5"}]}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["tax_total"] == "1.67"
    rest = await _invoice(app, "sales-orders", order["id"])
    assert (rest["subtotal"], rest["tax_total"]) == ("66.67", "18.00")


async def test_an_invoice_in_another_currency_is_not_a_share(
    fx_tenant: dict[str, Any], sales_tenant: dict[str, Any]
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, [("3", "33.335", "0", "27")])
    line = order["lines"][0]
    first = await _invoice(app, "sales-orders", order["id"], [{"line": line["id"], "qty": "1"}])
    changed = await patch_doc(app, SALES_INVOICE, first, {"currency_code": "KWD"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["subtotal"] == "33.335"
    rest = await _invoice(app, "sales-orders", order["id"])
    assert (rest["subtotal"], rest["tax_total"]) == ("66.67", "18.00")


async def test_an_invoice_bills_one_order(sales_tenant: dict[str, Any]) -> None:
    """Lines of two orders on one invoice are refused, so no total mixes them."""
    app = _app(sales_tenant)
    order = await _order(app, LINES[:1])
    customer = await create_doc(app, "crm.Customer", {"customer_name": "Other"})
    other = await _submit(
        app,
        ORDER,
        await create_doc(
            app,
            ORDER,
            {
                "customer": customer["id"],
                "order_date": "2026-02-01",
                "lines": [{"item": order["lines"][0]["item"], "qty": "1", "rate": "5"}],
            },
        ),
    )
    draft = await create_doc(
        app,
        SALES_INVOICE,
        {
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "sales_order": order["id"],
            "lines": [
                {"item": "W", "qty": "1", "rate": "40", "sales_order_line": source}
                for source in (order["lines"][0]["id"], other["lines"][0]["id"])
            ],
        },
    )
    refused = await submit_doc(app, SALES_INVOICE, draft)
    assert refused.status_code == 400, refused.text
    assert "belongs to another sales order" in refused.text


async def test_a_manual_invoice_has_discounts_too(invoicing_tenants: dict[str, Any]) -> None:
    app = _app(invoicing_tenants)
    values = {
        "customer": "ACME",
        "posting_date": "2026-02-10",
        "currency_code": "USD",
        "lines": [
            {
                "item": "Work",
                "qty": "3",
                "rate": "40",
                "discount_percent": "10",
                "tax_rate": "27",
            }
        ],
    }
    invoice = await _submit(app, SALES_INVOICE, await create_doc(app, SALES_INVOICE, values))
    assert invoice["grand_total"] == "137.16"
    await _check_ledger(invoicing_tenants, SALES_INVOICE, invoice)

    for percent in ("-1", "100.01"):
        values["lines"][0]["discount_percent"] = percent  # type: ignore[index]
        refused = await api_request(app, "POST", f"/api/v1/resource/{SALES_INVOICE}", json=values)
        assert refused.status_code == 400, refused.text


async def test_the_hungarian_pack_taxes_the_discounted_amount(
    hu_sales_tenant: dict[str, Any],
) -> None:
    """The tax rows, the lines and the ledger agree under a country pack."""
    app = _app(hu_sales_tenant)
    read = await api_request(app, "GET", "/api/v1/settings/core.TaxSettings")
    patched = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/core.TaxSettings",
        json={"version": read.json()["version"], "provider": "hu"},
    )
    assert patched.status_code == 200, patched.text
    # The pack charges its own rate where the order states none, so not here.
    order = await _order(app, LINES[:5])
    invoices = [
        await _submit(
            app,
            SALES_INVOICE,
            await _invoice(app, "sales-orders", order["id"], _selection(order, part)),
        )
        for part in range(3)
    ]
    assert _sum(invoices) == _totals(order)
    for invoice in invoices:
        _check_arithmetic(invoice)
        await _check_ledger(hu_sales_tenant, SALES_INVOICE, invoice)


@pytest.mark.parametrize("currency", CURRENCIES)
async def test_purchase_invoices_total_the_purchase_order(
    fx_tenant: dict[str, Any], purchasing_tenant: dict[str, Any], currency: str
) -> None:
    app = _app(purchasing_tenant)
    order = await _purchase_order(app, currency=currency)
    invoice = await _invoice(app, "purchase-orders", order["id"])
    assert _totals(invoice, PURCHASE_TOTALS) == _totals(order, PURCHASE_TOTALS)
    invoice = await _submit(app, PURCHASE_INVOICE, invoice)
    _check_arithmetic(invoice)
    await _check_ledger(purchasing_tenant, PURCHASE_INVOICE, invoice)


@pytest.mark.parametrize("currency", CURRENCIES)
async def test_partial_purchase_invoices_add_up_to_the_purchase_order(
    fx_tenant: dict[str, Any], purchasing_tenant: dict[str, Any], currency: str
) -> None:
    """One part from the order, two from receipts, which have no totals of their own."""
    app = _app(purchasing_tenant)
    order = await _purchase_order(app, currency=currency)
    drafts = [await _invoice(app, "purchase-orders", order["id"], _selection(order, 0))]
    for part in (1, 2):
        receipt = await _receive(app, order, part)
        drafts.append(await _invoice(app, "purchase-receipts", receipt["id"]))
    invoices = [await _submit(app, PURCHASE_INVOICE, draft) for draft in drafts]
    assert _sum(invoices, PURCHASE_TOTALS) == _totals(order, PURCHASE_TOTALS)
    for invoice in invoices:
        _check_arithmetic(invoice)
        await _check_ledger(purchasing_tenant, PURCHASE_INVOICE, invoice)


async def test_a_full_receipt_invoice_totals_the_purchase_order(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = _app(purchasing_tenant)
    order = await _purchase_order(app)
    receipt = await _receive(app, order)
    invoice = await _invoice(app, "purchase-receipts", receipt["id"])
    assert _totals(invoice, PURCHASE_TOTALS) == _totals(order, PURCHASE_TOTALS)


def _query(heading: str) -> str:
    """The SQL block under ``heading`` in the administrators' upgrade notes."""
    section = UPGRADE_NOTES.read_text().split(heading, 1)[1]
    found = re.search(r"```sql\n(.*?)```", section, re.DOTALL)
    assert found is not None
    return found.group(1)


async def _make_like_before(app: Any, order: Mapping[str, Any]) -> dict[str, Any]:
    """The invoice the old conversion made: the order's rate, and no discount."""
    return await create_doc(
        app,
        SALES_INVOICE,
        {
            "customer": "ACME",
            "posting_date": "2026-02-01",
            "currency_code": order["currency_code"],
            "sales_order": order["id"],
            "source_reference": order["name"],
            "lines": [
                {
                    "item": "Widget",
                    "item_id": line["item"],
                    "qty": line["qty"],
                    "rate": line["rate"],
                    "tax_rate": line["tax_rate"],
                    "sales_order_line": line["id"],
                }
                for line in order["lines"]
            ],
        },
    )


async def test_the_upgrade_notes_find_overbilled_invoices(
    fx_tenant: dict[str, Any], sales_tenant: dict[str, Any]
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, LINES[:1])
    damaged = await _submit(app, SALES_INVOICE, await _make_like_before(app, order))
    assert damaged["grand_total"] == "152.40"

    async def found() -> list[dict[str, Any]]:
        admin = await connect_admin()
        try:
            rows = await admin.fetch(_query("### Find invoices that billed more than their order"))
        finally:
            await admin.close()
        return [dict(row) for row in rows if row["tenant_id"] == sales_tenant["tenant_id"]]

    [row] = await found()
    assert (row["invoice"], row["sales_order"]) == (damaged["name"], order["name"])
    assert (row["billed_net"], row["order_net"]) == (Decimal("120.00"), Decimal("108.00"))
    assert (row["overbilled_net"], row["overbilled_with_tax"]) == (
        Decimal("12.00"),
        Decimal("15.24"),
    )

    # Correct it as the notes say, and it is no longer listed.
    cancelled = await cancel_doc(app, SALES_INVOICE, damaged)
    assert cancelled.status_code == 200, cancelled.text
    assert await found() == []
    corrected = await _invoice(app, "sales-orders", order["id"])
    assert corrected["grand_total"] == "137.16"
    assert await found() == []


@pytest.mark.parametrize("currency", CURRENCIES)
async def test_the_upgrade_notes_do_not_list_correct_invoices(
    fx_tenant: dict[str, Any], sales_tenant: dict[str, Any], currency: str
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, currency=currency)
    await _invoice(app, "sales-orders", order["id"], _selection(order, 0))
    for part in (1, 2):
        note = await _deliver(app, order, part)
        await _invoice(app, "delivery-notes", note["id"])
    admin = await connect_admin()
    try:
        for heading in (
            "### Find invoices that billed more than their order",
            "### Find delivery notes without the order's discount or tax",
        ):
            rows = await admin.fetch(_query(heading))
            assert [row for row in rows if row["tenant_id"] == sales_tenant["tenant_id"]] == []
    finally:
        await admin.close()


async def test_the_upgrade_notes_find_delivery_notes_without_the_discount(
    sales_tenant: dict[str, Any],
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, LINES[:1])
    note = await create_doc(
        app,
        DELIVERY,
        {
            "customer": order["customer"],
            "sales_order": order["id"],
            "posting_date": "2026-02-02",
            "warehouse": order["warehouse"],
            "lines": [
                {
                    "item": line["item"],
                    "qty": line["qty"],
                    "rate": line["rate"],
                    "sales_order_line": line["id"],
                }
                for line in order["lines"]
            ],
        },
    )
    admin = await connect_admin()
    try:
        rows = await admin.fetch(
            _query("### Find delivery notes without the order's discount or tax")
        )
    finally:
        await admin.close()
    [row] = [row for row in rows if row["tenant_id"] == sales_tenant["tenant_id"]]
    assert (row["delivery_note"], row["sales_order"]) == (note["name"], order["name"])
