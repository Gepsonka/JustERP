"""Simultaneous requests bill a source document once (issue #456).

``make-invoice`` drafts what is still open. Requests that come at the same
moment must see each other's drafts, or all of them bill the whole line and
none of the drafts can be submitted. The tests hold the source lines until
the requests queue on them, so they overlap on every run.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import hold_rows
from invoicing_helpers import (
    admin_dsn,
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    patch_doc,
    submit_doc,
)
from test_invoicing_conversion_totals import LINES, _order
from test_invoicing_overbilling import (
    DELIVERY,
    PURCHASE_INVOICE,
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


@pytest.mark.parametrize("delivery_first", [True, False])
async def test_delivering_and_billing_two_lines_do_not_deadlock(
    sales_tenant: dict[str, Any], delivery_first: bool
) -> None:
    """Both take the order's lines in id order.

    The later line is held. A request that began with it would wait with
    nothing in hand, the other one with the earlier line in hand.
    """
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _order(app, LINES[:2])
    later = max(UUID(line["id"]) for line in order["lines"])
    requests = [
        api_request(
            app,
            "POST",
            f"/api/v1/sales/orders/{order['id']}/make-delivery",
            json={"warehouse": order["warehouse"]},
        ),
        _make(app, "sales-orders", order["id"]),
    ]
    if not delivery_first:
        requests.reverse()

    async with hold_rows(admin_dsn(), HOLD_SALES_LINES, [later]) as queue:
        sent = []
        for waiting, request in enumerate(requests, start=1):
            sent.append(asyncio.create_task(request))
            await queue.waiting(waiting)
    responses = await asyncio.wait_for(asyncio.gather(*sent), timeout=30)

    assert [response.status_code for response in responses] == [201, 201], [
        response.text for response in responses
    ]


async def test_a_draft_note_is_refused_without_locking_anything(
    sales_tenant: dict[str, Any],
) -> None:
    """Saving a draft note locks it before the order's lines, a conversion after them."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    made = await api_request(
        app,
        "POST",
        f"/api/v1/sales/orders/{order['id']}/make-delivery",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    note = made.json()

    async with hold_rows(admin_dsn(), HOLD_SALES_LINES, [UUID(order["lines"][0]["id"])]) as queue:
        # Answered while the order's line is held by somebody else.
        refused = await asyncio.wait_for(_make(app, "delivery-notes", note["id"]), timeout=20)
        assert refused.status_code == 400, refused.text
        line = {"id": note["lines"][0]["id"], "qty": "5"}
        saved = asyncio.create_task(patch_doc(app, DELIVERY, note, {"lines": [line]}))
        await queue.waiting(1)
    response = await asyncio.wait_for(saved, timeout=30)
    assert response.status_code == 200, response.text


@asynccontextmanager
async def _gap_free(
    tenant_id: UUID, entity: str, series: str = "GF-.YYYY.-.#####"
) -> AsyncIterator[None]:
    """``entity`` takes its numbers from a gap-free series."""
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'naming_override', $3::jsonb)",
            tenant_id,
            entity,
            json.dumps({"series": series, "gap_free": True}),
        )
        invalidate_all_cached()
        yield
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        invalidate_all_cached()
        await admin.close()


async def _create_next_to_make(
    app: Any, held: tuple[str, str], make: Any, entity: str, values: dict[str, Any]
) -> None:
    """``make-invoice`` and an invoice typed by hand, on the same line at once.

    ``make-invoice`` queues first. If the other one had its number by the time
    it waits for the line, ``make-invoice`` would get the line and wait for
    the number.
    """
    query, line = held
    async with hold_rows(admin_dsn(), query, [UUID(line)]) as queue:
        made = asyncio.create_task(make)
        await queue.waiting(1)
        typed = asyncio.create_task(
            api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
        )
        await queue.waiting(2)
    responses = await asyncio.wait_for(asyncio.gather(made, typed), timeout=30)

    assert [response.status_code for response in responses] == [201, 201], [
        response.text for response in responses
    ]
    numbers = [responses[0].json()["invoice"]["name"], responses[1].json()["name"]]
    assert [name[-6:] for name in sorted(numbers)] == ["-00001", "-00002"]


@pytest.mark.parametrize("source", ["sales-orders", "delivery-notes"])
async def test_gap_free_sales_invoices_do_not_deadlock(
    sales_tenant: dict[str, Any], source: str
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    document, link = order, "sales_order_line"
    if source == "delivery-notes":
        document, link = await _delivery(app, masters, order), "delivery_note_line"
    line = document["lines"][0]["id"]

    async with _gap_free(sales_tenant["tenant_id"], SALES_INVOICE):
        await _create_next_to_make(
            app,
            (HOLD_SALES_LINES, order["lines"][0]["id"]),
            _make(app, source, document["id"], lines=[{"line": line, "qty": "1"}]),
            SALES_INVOICE,
            {
                "customer": "ACME",
                "posting_date": "2026-02-10",
                "lines": [{"item": "OB widget", "qty": "1", "rate": "50", link: line}],
            },
        )


async def test_gap_free_purchase_invoices_do_not_deadlock(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(purchasing_tenant["users"]["admin"], PURCHASE_ROLES)
    order = await _purchase_order(app, await _purchase_masters(app), qty="10")
    line = order["lines"][0]["id"]

    async with _gap_free(purchasing_tenant["tenant_id"], PURCHASE_INVOICE):
        await _create_next_to_make(
            app,
            (HOLD_PURCHASE_LINES, line),
            _make(app, "purchase-orders", order["id"], lines=[{"line": line, "qty": "1"}]),
            PURCHASE_INVOICE,
            {
                "supplier": "OB Supply",
                "posting_date": "2026-02-10",
                "lines": [
                    {"item": "OB part", "qty": "1", "rate": "30", "purchase_order_line": line}
                ],
            },
        )
