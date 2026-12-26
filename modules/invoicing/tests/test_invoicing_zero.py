"""An invoice may be worth zero when its source is (issue #456).

Free items and the last piece of a line whose parts already add up to its
amount are billed like everything else, so that a source can be invoiced to
the end. Such an invoice writes no ledger entries and is paid at once.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from invoicing_helpers import (
    api_request,
    cancel_doc,
    connect_admin,
    create_doc,
    fetch_gl,
    patch_doc,
    seed_invoice,
    submit_doc,
)
from test_invoicing_conversion_totals import (
    DELIVERY,
    ORDER,
    PURCHASE_INVOICE,
    PURCHASE_ORDER,
    RECEIPT,
    SALES_INVOICE,
    _app,
    _get,
    _invoice,
    _items,
    _order,
    _purchase_order,
    _receive,
    _submit,
)

pytestmark = pytest.mark.db

FREE = ("4", "25", "100", "27")
PAID_FOR = ("2", "100", "0", "10")
#: Two pieces for one cent: the first piece takes it, the second is worth nothing.
TINY = ("2", "0.005", "0", "0")


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await connect_admin()
    try:
        yield connection
    finally:
        await connection.close()


def _pick(order: Mapping[str, Any], index: int, qty: str) -> list[dict[str, str]]:
    return [{"line": order["lines"][index]["id"], "qty": qty}]


async def _nothing_left(app: Any, source: str, source_id: str) -> None:
    response = await api_request(
        app, "POST", f"/api/v1/invoicing/{source}/{source_id}/make-invoice", json={}
    )
    assert response.status_code == 409, response.text


async def _is_paid_without_entries(
    admin: asyncpg.Connection, tenant: Mapping[str, Any], entity: str, invoice: Mapping[str, Any]
) -> None:
    assert Decimal(invoice["grand_total"]) == 0
    assert (invoice["status"], Decimal(invoice["outstanding_amount"])) == ("Paid", 0)
    assert await fetch_gl(admin, tenant["tenant_id"], entity, UUID(invoice["id"])) == []


async def test_a_free_line_beside_a_normal_one(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    """Billed first, the free line closes; the rest posts as always."""
    app = _app(sales_tenant)
    order = await _order(app, [FREE, PAID_FOR])

    free = await _invoice(app, "sales-orders", order["id"], _pick(order, 0, "4"))
    free = await _submit(app, SALES_INVOICE, free)
    await _is_paid_without_entries(admin, sales_tenant, SALES_INVOICE, free)

    rest = await _submit(app, SALES_INVOICE, await _invoice(app, "sales-orders", order["id"]))
    assert [line["item_id"] for line in rest["lines"]] == [order["lines"][1]["item"]]
    assert (rest["status"], Decimal(rest["grand_total"])) == ("Unpaid", 220)
    assert Decimal(rest["grand_total"]) == Decimal(order["grand_total"])
    await _nothing_left(app, "sales-orders", order["id"])
    # The order's status follows what is delivered, not what is billed.
    assert (await _get(app, ORDER, order["id"]))["status"] == order["status"]


async def test_the_last_piece_is_worth_nothing(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, [TINY])

    first = await _invoice(app, "sales-orders", order["id"], _pick(order, 0, "1"))
    first = await _submit(app, SALES_INVOICE, first)
    assert (first["status"], first["grand_total"]) == ("Unpaid", order["grand_total"])

    last = await _submit(app, SALES_INVOICE, await _invoice(app, "sales-orders", order["id"]))
    await _is_paid_without_entries(admin, sales_tenant, SALES_INVOICE, last)
    await _nothing_left(app, "sales-orders", order["id"])


async def test_an_invoice_of_one_cent_of_tax_posts_it(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    """After a cancellation a piece may be worth nothing and still carry a cent of tax."""
    app = _app(sales_tenant)
    order = await _order(app, [("9", "0.004", "0", "27")])
    gone = await _invoice(app, "sales-orders", order["id"], _pick(order, 0, "4"))
    await _invoice(app, "sales-orders", order["id"], _pick(order, 0, "5"))
    gone = await _submit(app, SALES_INVOICE, gone)
    assert (await cancel_doc(app, SALES_INVOICE, gone)).status_code == 200

    invoice = await _invoice(app, "sales-orders", order["id"], _pick(order, 0, "1"))
    assert (Decimal(invoice["subtotal"]), Decimal(invoice["tax_total"])) == (0, Decimal("0.01"))
    invoice = await _submit(app, SALES_INVOICE, invoice)

    assert invoice["status"] == "Unpaid"
    entries = await fetch_gl(admin, sales_tenant["tenant_id"], SALES_INVOICE, invoice["id"])
    accounts = sales_tenant["accounts"]
    assert {(entry["account"], entry["debit"], entry["credit"]) for entry in entries} == {
        (accounts["6000"], Decimal("0.01"), Decimal(0)),
        (accounts["6200"], Decimal(0), Decimal("0.01")),
    }


async def test_a_free_item_in_partial_deliveries(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    """Each delivery of the free item is billed on its own."""
    app = _app(sales_tenant)
    order = await _order(app, [FREE])
    for qty in ("1", "3"):
        made = await api_request(
            app,
            "POST",
            f"/api/v1/sales/orders/{order['id']}/make-delivery",
            json={
                "warehouse": order["warehouse"],
                "lines": [{"sales_order_line": order["lines"][0]["id"], "qty": qty}],
            },
        )
        assert made.status_code == 201, made.text
        note = await _submit(app, "sales.DeliveryNote", made.json())
        invoice = await _invoice(app, "delivery-notes", note["id"])
        assert Decimal(invoice["lines"][0]["qty"]) == Decimal(qty)
        invoice = await _submit(app, SALES_INVOICE, invoice)
        await _is_paid_without_entries(admin, sales_tenant, SALES_INVOICE, invoice)
        await _nothing_left(app, "delivery-notes", note["id"])
    await _nothing_left(app, "sales-orders", order["id"])
    assert (await _get(app, ORDER, order["id"]))["status"] == "Completed"


@pytest.mark.parametrize("currency", ["USD", "JPY"])
async def test_a_free_purchase(
    purchasing_tenant: dict[str, Any],
    fx_tenant: dict[str, Any],
    admin: asyncpg.Connection,
    currency: str,
) -> None:
    """A supplier's free goods: ordered at a rate of zero, billed by receipt.

    The receipt has no currency of its own; the order's counts.
    """
    app = _app(purchasing_tenant)
    [item], warehouse = await _items(app, 1)
    supplier = await create_doc(app, "purchasing.Supplier", {"supplier_name": "ACME Supply"})
    order = await create_doc(
        app,
        PURCHASE_ORDER,
        {
            "supplier": supplier["id"],
            "order_date": "2026-02-01",
            "currency_code": currency,
            "lines": [{"item": item, "qty": "5", "rate": "0", "tax_rate": "27"}],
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
    order["warehouse"] = warehouse
    receipt = await _receive(app, order)

    invoice = await _invoice(app, "purchase-receipts", receipt["id"])
    assert invoice["currency_code"] == currency
    invoice = await _submit(app, PURCHASE_INVOICE, invoice)

    await _is_paid_without_entries(admin, purchasing_tenant, PURCHASE_INVOICE, invoice)
    await _nothing_left(app, "purchase-orders", order["id"])


async def test_a_zero_invoice_under_the_hungarian_tax_rules(
    hu_sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    app = _app(hu_sales_tenant)
    settings = await _get_tax_settings(app)
    used = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/core.TaxSettings",
        json={"version": settings["version"], "provider": "hu"},
    )
    assert used.status_code == 200, used.text
    order = await _order(app, [FREE])

    invoice = await _invoice(app, "sales-orders", order["id"])
    invoice = await _submit(app, SALES_INVOICE, invoice)

    await _is_paid_without_entries(admin, hu_sales_tenant, SALES_INVOICE, invoice)
    [row] = invoice["tax_breakdown"]
    assert row["tax_category"] == "standard"
    assert (Decimal(row["taxable_base"]), Decimal(row["tax_amount"])) == (0, 0)


async def _get_tax_settings(app: Any) -> dict[str, Any]:
    response = await api_request(app, "GET", "/api/v1/settings/core.TaxSettings")
    assert response.status_code == 200, response.text
    document: dict[str, Any] = response.json()
    return document


async def test_cancelling_a_zero_invoice_opens_the_line_again(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, [FREE])
    invoice = await _submit(app, SALES_INVOICE, await _invoice(app, "sales-orders", order["id"]))

    cancelled = await cancel_doc(app, SALES_INVOICE, invoice)

    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "Cancelled"
    assert await fetch_gl(admin, sales_tenant["tenant_id"], SALES_INVOICE, invoice["id"]) == []
    again = await _invoice(app, "sales-orders", order["id"])
    assert Decimal(again["lines"][0]["qty"]) == 4


async def test_a_closed_year_takes_no_zero_invoice(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    """Neither a new one, nor the cancellation of one that is in it."""
    app = _app(sales_tenant)
    order = await _order(app, [FREE])
    today = datetime.now(UTC).date()
    await admin.execute(
        "INSERT INTO accounting.fiscal_year (tenant_id, name, year_name, start_date, end_date)"
        " VALUES ($1, 'FY', 'FY', $2, $3)",
        sales_tenant["tenant_id"],
        today.replace(month=1, day=1),
        today.replace(month=12, day=31),
    )
    invoice = await _submit(
        app,
        SALES_INVOICE,
        await _invoice(app, "sales-orders", order["id"], _pick(order, 0, "1")),
    )
    draft = await _invoice(app, "sales-orders", order["id"])
    outside = await patch_doc(app, SALES_INVOICE, draft, {"posting_date": "2001-05-01"})
    assert outside.status_code == 200, outside.text
    refused = await submit_doc(app, SALES_INVOICE, outside.json())
    assert refused.status_code == 400, refused.text
    assert "fiscal year" in refused.json()["detail"]
    draft = (
        await patch_doc(app, SALES_INVOICE, outside.json(), {"posting_date": today.isoformat()})
    ).json()

    await admin.execute(
        "UPDATE accounting.fiscal_year SET is_closed = true WHERE tenant_id = $1",
        sales_tenant["tenant_id"],
    )
    for refused in (
        await submit_doc(app, SALES_INVOICE, draft),
        await cancel_doc(app, SALES_INVOICE, invoice),
    ):
        assert refused.status_code == 400, refused.text
        assert "closed" in refused.json()["detail"]


async def test_a_forgotten_price_is_still_refused(sales_tenant: dict[str, Any]) -> None:
    """Zero is only right where the source says so."""
    app = _app(sales_tenant)
    by_hand = await seed_invoice(
        app, SALES_INVOICE, lines=[{"item": "Consulting", "qty": "1", "rate": "0"}]
    )
    order = await _order(app, [PAID_FOR, FREE])
    billed = await _invoice(app, "sales-orders", order["id"])
    cleared = await patch_doc(
        app,
        SALES_INVOICE,
        billed,
        {
            "lines": [
                {"id": billed["lines"][0]["id"], "rate": "0"},
                {"id": billed["lines"][1]["id"]},
            ]
        },
    )
    assert cleared.status_code == 200, cleared.text
    assert Decimal(cleared.json()["grand_total"]) == 0

    for invoice in (by_hand, cleared.json()):
        refused = await submit_doc(app, SALES_INVOICE, invoice)
        assert refused.status_code == 400, refused.text
        assert refused.json()["errors"][0]["code"] == "invoicing.error.total_not_positive"
        assert refused.json()["detail"].startswith("The document total must be greater than zero.")


async def _written_by_hand(
    app: Any, order: Mapping[str, Any], lines: list[dict[str, str]], **header: str
) -> dict[str, Any]:
    return await create_doc(
        app,
        SALES_INVOICE,
        {
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "currency_code": order["currency_code"],
            "sales_order": order["id"],
            "lines": lines,
            **header,
        },
    )


async def _refused_as_zero(app: Any, entity: str, invoice: Mapping[str, Any]) -> None:
    assert Decimal(invoice["grand_total"]) == 0
    refused = await submit_doc(app, entity, dict(invoice))
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "invoicing.error.total_not_positive"


@pytest.mark.parametrize(
    ("order_line", "changed", "header"),
    [
        # Ten lines of 0.40 are 4.00 USD, but each rounds to no yen at all.
        (("10", "0.40", "0", "0"), {}, {"currency_code": "JPY", "exchange_rate": "0.0067"}),
        (("10", "0.01", "0", "0"), {"discount_percent": "60"}, {}),
        (("10", "0.01", "0", "0"), {"rate": "0.004"}, {}),
    ],
    ids=["currency", "discount", "rate"],
)
async def test_zero_on_other_terms_than_the_sources_is_refused(
    sales_tenant: dict[str, Any],
    fx_tenant: dict[str, Any],
    order_line: tuple[str, str, str, str],
    changed: dict[str, str],
    header: dict[str, str],
) -> None:
    """The order's lines are worth something: such an invoice would close them for nothing."""
    app = _app(sales_tenant)
    order = await _order(app, [order_line])
    [line] = order["lines"]
    billed = {
        "item": "x",
        "item_id": line["item"],
        "qty": "1",
        "rate": line["rate"],
        "tax_rate": "0",
        "sales_order_line": line["id"],
        **changed,
    }

    await _refused_as_zero(
        app, SALES_INVOICE, await _written_by_hand(app, order, [billed] * 10, **header)
    )


async def test_the_price_on_the_delivery_note_counts_before_the_orders(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    app = _app(sales_tenant)
    order = await _order(app, [("10", "0", "0", "0")])

    async def billed(rate: str) -> dict[str, Any]:
        """An invoice of five pieces, delivered at ``rate``."""
        made = await api_request(
            app,
            "POST",
            f"/api/v1/sales/orders/{order['id']}/make-delivery",
            json={
                "warehouse": order["warehouse"],
                "lines": [{"sales_order_line": order["lines"][0]["id"], "qty": "5"}],
            },
        )
        note = made.json()
        priced = await patch_doc(
            app, DELIVERY, note, {"lines": [{"id": note["lines"][0]["id"], "rate": rate}]}
        )
        assert priced.status_code == 200, priced.text
        note = await _submit(app, DELIVERY, priced.json())
        return await _invoice(app, "delivery-notes", note["id"])

    paid_for = await billed("50")
    assert Decimal(paid_for["grand_total"]) == 250
    line = {"id": paid_for["lines"][0]["id"], "rate": "0"}
    cleared = await patch_doc(app, SALES_INVOICE, paid_for, {"lines": [line]})
    await _refused_as_zero(app, SALES_INVOICE, cleared.json())

    free = await _submit(app, SALES_INVOICE, await billed("0"))
    await _is_paid_without_entries(admin, sales_tenant, SALES_INVOICE, free)


async def test_a_receipt_without_a_price_is_not_free(purchasing_tenant: dict[str, Any]) -> None:
    """What the receipt does not say, the order does."""
    app = _app(purchasing_tenant)
    order = await _purchase_order(app)
    ordered = order["lines"][0]
    receipt = await create_doc(
        app,
        RECEIPT,
        {
            "supplier": order["supplier"],
            "purchase_order": order["id"],
            "posting_date": "2026-02-05",
            "warehouse": order["warehouse"],
            "lines": [{"item": ordered["item"], "qty": "1", "purchase_order_line": ordered["id"]}],
        },
    )
    assert receipt["lines"][0]["rate"] is None
    receipt = await _submit(app, RECEIPT, receipt)
    invoice = await _invoice(app, "purchase-receipts", receipt["id"])
    assert Decimal(invoice["lines"][0]["rate"]) == Decimal(ordered["rate"])

    line = {"id": invoice["lines"][0]["id"], "rate": "0"}
    cleared = await patch_doc(app, PURCHASE_INVOICE, invoice, {"lines": [line]})
    await _refused_as_zero(app, PURCHASE_INVOICE, cleared.json())


async def test_less_than_a_cent_in_the_base_currency(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    """The customer owes one forint and the ledger could not show it: refused.

    The way out in the user guide: bill it together with something else.
    """
    app = _app(sales_tenant)
    order = await _order(app, [("10", "1", "0", "0")], currency="HUF")
    [line] = order["lines"]
    last = {
        "item": "x",
        "item_id": line["item"],
        "qty": "10",
        "rate": "1",
        "sales_order_line": line["id"],
    }
    header = {"exchange_rate": "0.0025"}
    most = await _written_by_hand(app, order, [{**last, "qty": "9"}], **header)
    await _submit(app, SALES_INVOICE, most)

    alone = await _written_by_hand(app, order, [{**last, "qty": "1"}], **header)
    for language, wording in (("en", "smallest amount in USD"), ("hu", "alapdeviza (USD)")):
        refused = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{SALES_INVOICE}/{alone['id']}/actions/submit",
            json={"version": alone["version"]},
            headers={"Accept-Language": language},
        )
        assert refused.status_code == 400, refused.text
        assert refused.json()["errors"][0]["code"] == "invoicing.error.below_base_unit"
        assert wording in refused.json()["detail"]
    assert (await _get(app, SALES_INVOICE, alone["id"]))["docstatus"] == 0

    other = {"item": "Other work", "qty": "1", "rate": "5000"}
    line_id = alone["lines"][0]["id"]
    together = await patch_doc(app, SALES_INVOICE, alone, {"lines": [{"id": line_id}, other]})
    assert together.status_code == 200, together.text
    invoice = await _submit(app, SALES_INVOICE, together.json())
    entries = await fetch_gl(admin, sales_tenant["tenant_id"], SALES_INVOICE, UUID(invoice["id"]))
    assert sum(entry["debit"] for entry in entries) == Decimal("12.50")
    await _nothing_left(app, "sales-orders", order["id"])


async def test_an_invoice_that_lost_its_entries_is_not_cancelled(
    sales_tenant: dict[str, Any], admin: asyncpg.Connection
) -> None:
    """Only an invoice worth zero has none to reverse."""
    app = _app(sales_tenant)
    order = await _order(app, [PAID_FOR])
    invoice = await _submit(app, SALES_INVOICE, await _invoice(app, "sales-orders", order["id"]))
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = 'replica'")
        await admin.execute(
            "DELETE FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
            sales_tenant["tenant_id"],
            UUID(invoice["id"]),
        )

    refused = await cancel_doc(app, SALES_INVOICE, invoice)

    assert refused.status_code >= 400, refused.text
    assert (await _get(app, SALES_INVOICE, invoice["id"]))["docstatus"] == 1
