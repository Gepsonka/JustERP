"""Simultaneous requests bill a source document once (issue #456).

``make-invoice`` drafts what is still open. Requests that come at the same
moment must see each other's drafts, or all of them bill the whole line and
none of the drafts can be submitted. The tests hold the source lines until
the requests queue on them, so they overlap on every run.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.testing import hold_rows
from invoicing_helpers import (
    admin_dsn,
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    submit_doc,
)
from test_invoicing_overbilling import (
    SALES_INVOICE,
    SALES_ORDER,
    _delivery,
    _purchase_masters,
    _purchase_order,
    _receipt,
    _sales_masters,
    _sales_order,
)

pytestmark = pytest.mark.db

PURCHASE_ROLES = ("Tenant Admin", "Purchase User", "Purchase Manager", "Director")
#: As many as the review of #446 sent at once.
REQUESTS = 16

HOLD_SALES_LINES = "SELECT id FROM sales.sales_order_line WHERE id = ANY($1) FOR UPDATE"
HOLD_PURCHASE_LINES = "SELECT id FROM purchasing.purchase_order_line WHERE id = ANY($1) FOR UPDATE"


async def _make(app: Any, source: str, source_id: str, **body: Any) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/invoicing/{source}/{source_id}/make-invoice", json=body
    )


async def _at_once(hold: str, lines: list[str], *requests: Any, waiting: int = 2) -> list[Any]:
    """Send ``requests`` while the lines are held; let go once ``waiting`` queue."""
    async with hold_rows(admin_dsn(), hold, [UUID(line) for line in lines]) as queue:
        sent = asyncio.gather(*requests)
        await queue.waiting(waiting)
    return list(await asyncio.wait_for(sent, timeout=60))


async def _drafts(tenant_id: UUID, table: str) -> list[Decimal]:
    """The line quantities of all draft invoices."""
    admin = await connect_admin()
    try:
        rows = await admin.fetch(
            f"SELECT l.qty FROM invoicing.{table}_line l"  # noqa: S608 fixed names
            f" JOIN invoicing.{table} i ON i.id = l.parent_id AND i.tenant_id = l.tenant_id"
            " WHERE l.tenant_id = $1 AND i.docstatus = 0 AND i.deleted_at IS NULL",
            tenant_id,
        )
        return [row["qty"] for row in rows]
    finally:
        await admin.close()


def _only_one(responses: list[Any]) -> tuple[Any, list[Any]]:
    """The one request that made a draft, and the others, all refused with a 409."""
    made = [response for response in responses if response.status_code == 201]
    refused = [response for response in responses if response.status_code == 409]
    assert (len(made), len(refused)) == (1, len(responses) - 1), [
        (response.status_code, response.text[:200]) for response in responses
    ]
    return made[0], refused


@pytest.mark.parametrize("source", ["sales-orders", "delivery-notes"])
async def test_simultaneous_requests_make_one_sales_draft(
    sales_tenant: dict[str, Any], source: str
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    document = order if source == "sales-orders" else await _delivery(app, masters, order)

    responses = await _at_once(
        HOLD_SALES_LINES,
        [order["lines"][0]["id"]],
        *(_make(app, source, document["id"]) for _ in range(REQUESTS)),
    )

    made, refused = _only_one(responses)
    name = made.json()["invoice"]["name"]
    assert await _drafts(sales_tenant["tenant_id"], "sales_invoice") == [Decimal(10)]
    # The others are told which draft is in the way.
    for response in refused:
        assert "retryable" not in response.text
        assert name in response.json()["detail"]
    # And that draft can be submitted.
    draft = await api_request(
        app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{made.json()['invoice']['id']}"
    )
    submitted = await submit_doc(app, SALES_INVOICE, draft.json())
    assert submitted.status_code == 200, submitted.text


@pytest.mark.parametrize("source", ["purchase-orders", "purchase-receipts"])
async def test_simultaneous_requests_make_one_purchase_draft(
    purchasing_tenant: dict[str, Any], source: str
) -> None:
    app = app_for(purchasing_tenant["users"]["admin"], PURCHASE_ROLES)
    masters = await _purchase_masters(app)
    order = await _purchase_order(app, masters, qty="10")
    document = order if source == "purchase-orders" else await _receipt(app, masters, order)

    responses = await _at_once(
        HOLD_PURCHASE_LINES,
        [order["lines"][0]["id"]],
        *(_make(app, source, document["id"]) for _ in range(REQUESTS)),
    )

    made, refused = _only_one(responses)
    name = made.json()["invoice"]["name"]
    assert all(name in response.json()["detail"] for response in refused)
    assert await _drafts(purchasing_tenant["tenant_id"], "purchase_invoice") == [Decimal(10)]


async def test_an_order_and_its_delivery_are_not_both_billed(
    sales_tenant: dict[str, Any],
) -> None:
    """The delivery note bills the order's line, so both routes take turns on it."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    note = await _delivery(app, masters, order)

    responses = await _at_once(
        HOLD_SALES_LINES,
        [order["lines"][0]["id"]],
        _make(app, "sales-orders", order["id"]),
        _make(app, "delivery-notes", note["id"]),
    )

    _only_one(responses)
    assert await _drafts(sales_tenant["tenant_id"], "sales_invoice") == [Decimal(10)]


async def test_simultaneous_parts_share_the_line(sales_tenant: dict[str, Any]) -> None:
    """Four requests for 4 of 10: two fit, two are refused with what is left."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    line = order["lines"][0]["id"]

    responses = await _at_once(
        HOLD_SALES_LINES,
        [line],
        *(
            _make(app, "sales-orders", order["id"], lines=[{"line": line, "qty": "4"}])
            for _ in range(4)
        ),
    )

    assert sorted(response.status_code for response in responses) == [201, 201, 400, 400]
    names = [r.json()["invoice"]["name"] for r in responses if r.status_code == 201]
    for refused in (r for r in responses if r.status_code == 400):
        assert "only 2 left to invoice" in refused.json()["detail"]
        assert all(name in refused.json()["detail"] for name in names)


async def test_drafts_of_two_orders_do_not_deadlock(sales_tenant: dict[str, Any]) -> None:
    """Two drafts name the lines of two orders in opposite order.

    The later line is held. If a request locked lines in the order its own
    rows have them, the first would wait for the later line with nothing in
    hand, and the second with the earlier one in hand: once the first gets the
    later line, each waits for the other.
    """
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    orders = [await _sales_order(app, masters), await _sales_order(app, masters)]
    earlier, later = sorted(UUID(order["lines"][0]["id"]) for order in orders)

    def draft(*lines: UUID) -> Any:
        return create_doc(
            app,
            SALES_INVOICE,
            {
                "customer": "ACME",
                "posting_date": "2026-02-10",
                "lines": [
                    {"item": "OB widget", "qty": "1", "rate": "50", "sales_order_line": str(line)}
                    for line in lines
                ],
            },
        )

    async with hold_rows(admin_dsn(), HOLD_SALES_LINES, [later]) as queue:
        first = asyncio.create_task(draft(later, earlier))
        await queue.waiting(1)
        second = asyncio.create_task(draft(earlier, later))
        await queue.waiting(2)
    # ``create_doc`` asserts a 201; a deadlock is a 409.
    await asyncio.wait_for(asyncio.gather(first, second), timeout=30)


async def test_billing_next_to_submit_cancel_and_amend(sales_tenant: dict[str, Any]) -> None:
    """Every action on the invoices of one order at once: all go through."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    note = await _delivery(app, masters, order)
    line = note["lines"][0]["id"]

    async def part() -> dict[str, Any]:
        made = await _make(app, "delivery-notes", note["id"], lines=[{"line": line, "qty": "1"}])
        assert made.status_code == 201, made.text
        invoice = await api_request(
            app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{made.json()['invoice']['id']}"
        )
        document: dict[str, Any] = invoice.json()
        return document

    draft, submitted, cancelled = await part(), await part(), await part()
    submitted = (await submit_doc(app, SALES_INVOICE, submitted)).json()
    cancelled = (await submit_doc(app, SALES_INVOICE, cancelled)).json()
    cancelled = (await cancel_doc(app, SALES_INVOICE, cancelled)).json()

    responses = await _at_once(
        HOLD_SALES_LINES,
        [order["lines"][0]["id"]],
        _make(app, "delivery-notes", note["id"], lines=[{"line": line, "qty": "1"}]),
        _make(
            app,
            "sales-orders",
            order["id"],
            lines=[{"line": order["lines"][0]["id"], "qty": "1"}],
        ),
        submit_doc(app, SALES_INVOICE, draft),
        cancel_doc(app, SALES_INVOICE, submitted),
        api_request(
            app,
            "POST",
            f"/api/v1/resource/{SALES_INVOICE}/{cancelled['id']}/actions/amend",
            json={"version": cancelled["version"]},
        ),
        # All but the cancel, which needs no source line.
        waiting=4,
    )

    assert [response.status_code for response in responses] == [201, 201, 200, 200, 200], [
        response.text for response in responses
    ]


async def test_a_source_cancelled_while_waiting_is_not_billed(
    sales_tenant: dict[str, Any],
) -> None:
    """The request reads the order after its turn has come, not before."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")

    async with hold_rows(admin_dsn(), HOLD_SALES_LINES, [UUID(order["lines"][0]["id"])]) as queue:
        made = asyncio.create_task(_make(app, "sales-orders", order["id"]))
        await queue.waiting(1)
        cancelled = await cancel_doc(app, SALES_ORDER, order)
        assert cancelled.status_code == 200, cancelled.text

    response = await asyncio.wait_for(made, timeout=30)
    assert response.status_code == 400, response.text
    assert await _drafts(sales_tenant["tenant_id"], "sales_invoice") == []
