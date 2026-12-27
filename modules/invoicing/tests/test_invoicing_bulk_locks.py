"""One request that creates several gap-free invoices (issue #502).

It locks the source lines of all its invoices and then the counters, as a
request with one invoice does. If it locked invoice by invoice, it would hold
the first one's number while it waits for the second one's line.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.testing import hold_rows
from invoicing_helpers import admin_dsn, api_request, app_for, connect_admin
from test_invoicing_overbilling import (
    CUSTOMER,
    PURCHASE_INVOICE,
    SALES_INVOICE,
    _purchase_masters,
    _purchase_order,
    _sales_masters,
    _sales_order,
    create_doc,
)
from test_invoicing_simultaneous import (
    HOLD_PURCHASE_LINES,
    HOLD_SALES_LINES,
    PURCHASE_ROLES,
    _drafts,
    _gap_free,
    _make,
)

pytestmark = pytest.mark.db

ADDRESS = "crm.Address"
HOLD_COUNTER = "SELECT * FROM core.naming_counter WHERE series_key = ANY($1) FOR UPDATE"


def _invoice(line: str, *, qty: str = "1", customer: str = "ACME") -> dict[str, Any]:
    return {
        "customer": customer,
        "posting_date": "2026-02-10",
        "lines": [{"item": "OB widget", "qty": qty, "rate": "50", "sales_order_line": line}],
    }


def _bulk(
    app: Any, *items: dict[str, Any], entity: str = SALES_INVOICE, atomic: bool = True
) -> Any:
    return api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/bulk?atomic={str(atomic).lower()}",
        json={"mode": "create", "items": list(items)},
    )


def _single(app: Any, item: dict[str, Any], entity: str = SALES_INVOICE) -> Any:
    return api_request(app, "POST", f"/api/v1/resource/{entity}", json=item)


async def _numbers(tenant_id: UUID, table: str = "sales_invoice") -> list[str]:
    admin = await connect_admin()
    try:
        rows = await admin.fetch(
            f"SELECT name FROM invoicing.{table} WHERE tenant_id = $1",  # noqa: S608 fixed names
            tenant_id,
        )
        return sorted(row["name"] for row in rows)
    finally:
        await admin.close()


async def _in_turn(hold: str, held: Any, *requests: Any) -> None:
    """Queue ``requests`` one after the other behind ``held``; all must succeed."""
    async with hold_rows(admin_dsn(), hold, [held]) as queue:
        sent = []
        for waiting, request in enumerate(requests, start=1):
            sent.append(asyncio.create_task(request))
            await queue.waiting(waiting)
    responses = await asyncio.wait_for(asyncio.gather(*sent), timeout=30)
    assert [response.status_code for response in responses] == [201] * len(requests), [
        response.text for response in responses
    ]


async def _two_sales_lines(app: Any, qty: str = "10") -> list[str]:
    """The lines of two orders, the one that is locked first in front."""
    masters = await _sales_masters(app)
    orders = [await _sales_order(app, masters, qty), await _sales_order(app, masters, qty)]
    return sorted((order["lines"][0]["id"] for order in orders), key=UUID)


@pytest.mark.parametrize("atomic", [True, False])
async def test_bulk_sales_invoices_beside_a_single_one(
    sales_tenant: dict[str, Any], atomic: bool
) -> None:
    """The single one is first in the queue for the line of the second item."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    earlier, later = await _two_sales_lines(app)

    async with _gap_free(sales_tenant["tenant_id"], SALES_INVOICE):
        await _in_turn(
            HOLD_SALES_LINES,
            UUID(later),
            _single(app, _invoice(later)),
            _bulk(app, _invoice(earlier), _invoice(later), atomic=atomic),
        )
        names = await _numbers(sales_tenant["tenant_id"])
    assert [name[-6:] for name in names] == ["-00001", "-00002", "-00003"]


async def test_two_bulk_requests_in_opposite_order(sales_tenant: dict[str, Any]) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    earlier, later = await _two_sales_lines(app)

    async with _gap_free(sales_tenant["tenant_id"], SALES_INVOICE):
        await _in_turn(
            HOLD_SALES_LINES,
            UUID(later),
            _bulk(app, _invoice(later), _invoice(earlier)),
            _bulk(app, _invoice(earlier), _invoice(later)),
        )


async def test_bulk_purchase_invoices_beside_a_single_one(
    purchasing_tenant: dict[str, Any],
) -> None:
    app = app_for(purchasing_tenant["users"]["admin"], PURCHASE_ROLES)
    masters = await _purchase_masters(app)
    orders = [await _purchase_order(app, masters), await _purchase_order(app, masters)]
    earlier, later = sorted((order["lines"][0]["id"] for order in orders), key=UUID)

    def invoice(line: str) -> dict[str, Any]:
        return {
            "supplier": "OB Supply",
            "posting_date": "2026-02-10",
            "lines": [{"item": "OB part", "qty": "1", "rate": "30", "purchase_order_line": line}],
        }

    async with _gap_free(purchasing_tenant["tenant_id"], PURCHASE_INVOICE):
        await _in_turn(
            HOLD_PURCHASE_LINES,
            UUID(later),
            _single(app, invoice(later), PURCHASE_INVOICE),
            _bulk(app, invoice(earlier), invoice(later), entity=PURCHASE_INVOICE),
        )


async def test_series_with_a_field_lock_their_counters_in_one_order(
    sales_tenant: dict[str, Any],
) -> None:
    """Each customer has a counter; two requests want both, in opposite order."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    lines = await _two_sales_lines(app)
    acme, beta = (_invoice(lines[0]), _invoice(lines[1], customer="BETA"))
    for item in (acme, beta):
        item["lines"] = [{"item": "free text", "qty": "1", "rate": "50"}]

    async with _gap_free(sales_tenant["tenant_id"], SALES_INVOICE, "GF-{customer}-.#####"):
        assert (await _bulk(app, acme, beta)).status_code == 201
        await _in_turn(HOLD_COUNTER, "GF-BETA-", _bulk(app, beta, acme), _bulk(app, acme, beta))
        names = await _numbers(sales_tenant["tenant_id"])
    assert names == [f"GF-{who}-0000{n}" for who in ("ACME", "BETA") for n in (1, 2, 3)]


async def test_the_users_default_customer_counts_for_the_locks(
    sales_tenant: dict[str, Any],
) -> None:
    """An address without a customer gets the user's default one, and its counter."""
    admin_app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(admin_app)
    other = await create_doc(admin_app, CUSTOMER, {"customer_name": "BETA"})
    usual, second = sorted((masters["customer"]["id"], other["id"]))
    clerk = sales_tenant["users"]["clerk"]
    admin = await connect_admin()
    try:
        await admin.executemany(
            "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value, is_default)"
            " VALUES ($1, $2, 'crm.Customer', $3, $4)",
            [
                (clerk["tenant_id"], clerk["user_id"], usual, True),
                (clerk["tenant_id"], clerk["user_id"], second, False),
            ],
        )
    finally:
        await admin.close()
    app = app_for(clerk, ("Tenant Admin",))

    def address(customer: str | None = None) -> dict[str, Any]:
        given = {} if customer is None else {"customer": customer}
        return {**given, "address_line1": "Main street 1", "city": "Budapest"}

    async with _gap_free(sales_tenant["tenant_id"], ADDRESS, "GF-{customer}-.#####"):
        first = await _bulk(app, address(usual), address(second), entity=ADDRESS)
        assert first.status_code == 201, first.text
        await _in_turn(
            HOLD_COUNTER,
            f"GF-{second}-",
            _bulk(app, address(second), address(), entity=ADDRESS),
            _bulk(app, address(usual), address(second), entity=ADDRESS),
        )


async def test_a_failed_request_leaves_no_document_and_no_gap(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    tenant_id = sales_tenant["tenant_id"]
    line, _ = await _two_sales_lines(app)
    wrong = {**_invoice(line), "posting_date": "no date"}

    async with _gap_free(tenant_id, SALES_INVOICE):
        refused = await _bulk(app, _invoice(line), wrong)
        assert refused.status_code == 400, refused.text
        assert await _numbers(tenant_id) == []

        # A request that fails completely has locked the counter all the same.
        nothing = await _bulk(app, wrong, wrong, atomic=False)
        assert nothing.status_code == 207, nothing.text
        assert await _numbers(tenant_id) == []

        partly = await _bulk(app, _invoice(line), wrong, _invoice(line), atomic=False)
        assert partly.status_code == 207, partly.text
        assert (await _single(app, _invoice(line))).status_code == 201
        names = await _numbers(tenant_id)
    assert [name[-6:] for name in names] == ["-00001", "-00002", "-00003"]


@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param({"customer": "A\x00"}, id="a NUL in the series"),
        pytest.param({"posting_date": "no date"}, id="a wrong header"),
        pytest.param(
            {"lines": [{"item": "x", "qty": "1", "rate": "1", "sales_order_line": "no id"}]},
            id="a wrong row",
        ),
    ],
)
async def test_a_wrong_document_does_not_keep_the_good_ones_out(
    sales_tenant: dict[str, Any], wrong: dict[str, Any]
) -> None:
    """Locking ahead refuses nothing: each document gets its own answer."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    tenant_id = sales_tenant["tenant_id"]
    line, _ = await _two_sales_lines(app)
    good = _invoice(line)

    async with _gap_free(tenant_id, SALES_INVOICE, "GF-{customer}-.#####"):
        partly = await _bulk(app, good, {**good, **wrong}, good, atomic=False)
        assert partly.status_code == 207, partly.text
        assert await _numbers(tenant_id) == ["GF-ACME-00001", "GF-ACME-00002"]

        refused = await _bulk(app, good, {**good, **wrong}, good)
        assert refused.status_code == 400, refused.text
        assert await _numbers(tenant_id) == ["GF-ACME-00001", "GF-ACME-00002"]


async def test_a_conversion_sees_all_drafts_of_a_bulk_request(
    sales_tenant: dict[str, Any],
) -> None:
    """Two requests draft 2 x 2 of 10 pieces each, and a conversion bills the rest."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    line = order["lines"][0]["id"]
    two = _invoice(line, qty="2")

    async with _gap_free(sales_tenant["tenant_id"], SALES_INVOICE):
        await _in_turn(
            HOLD_SALES_LINES,
            UUID(line),
            _bulk(app, two, two),
            _bulk(app, two, two),
            _make(app, "sales-orders", order["id"]),
        )
        names = await _numbers(sales_tenant["tenant_id"])
    assert [name[-6:] for name in names] == [f"-0000{number}" for number in range(1, 6)]
    assert await _drafts(sales_tenant["tenant_id"], "sales_invoice") == [Decimal(2)] * 5
