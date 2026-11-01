"""Pilot quote-to-delivery flow (issue #58, Phase 2 exit criterion).

End-to-end coverage through the real HTTP API on the pilot tenant
(strict modules, one user per role, masters seeded via the API):

Quotation (Sales User) -> Sent -> Accepted -> ``make-order`` -> Sales
Order submit -> ``make-delivery`` -> Delivery Note submit (stock falls,
order Completes) -> cancel the delivery as Sales Manager (reversal
posts, the bin is restored).

Negatives: a Stock-User-only user cannot create a quotation and cannot
submit a sales order; another tenant's documents read as 404 on both
flow actions and the generic API; delivering more than is stocked is
refused and posts nothing.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from pilot_fixture import (
    ADMIN_DSN,
    PILOT_MODULES,
    PILOT_ROLE_GRANTS,
    accept_quotation,
    api_request,
    app_for_role,
    bin_qty,
    create,
    ledger_rows,
    pilot_memberships,
    pilot_tenant,
    transition,
)

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"

MAKE_ORDER = "/api/v1/sales/quotations/{id}/make-order"
MAKE_DELIVERY = "/api/v1/sales/orders/{id}/make-delivery"


@pytest_asyncio.fixture
async def pilot() -> Any:
    """One pilot tenant with masters seeded (function-scoped, deleted after)."""
    async with pilot_tenant("qtd") as data:
        yield data


async def test_pilot_enables_exactly_the_pilot_modules(pilot: dict[str, Any]) -> None:
    """Strict enablement, seeded memberships and the Main warehouse."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        from pilot_fixture import enabled_modules

        assert await enabled_modules(admin, pilot["tenant_id"]) == sorted(PILOT_MODULES)
        memberships = await pilot_memberships(admin, pilot["tenant_id"])
        users = pilot["users"]
        assert set(memberships) == {str(v["user_id"]) for v in users.values()}
        by_role = {str(v["user_id"]): role for role, v in users.items()}
        for user_id, granted in memberships.items():
            assert sorted(granted) == sorted(PILOT_ROLE_GRANTS[by_role[user_id]])
        main = await admin.fetchval(
            "SELECT warehouse_name FROM inventory.warehouse"
            " WHERE tenant_id = $1 AND warehouse_name = 'Main'",
            pilot["tenant_id"],
        )
        assert main == "Main"
    finally:
        await admin.close()


async def test_pilot_quote_to_delivery_end_to_end(pilot: dict[str, Any]) -> None:
    """Acceptance: pilot Quotation -> Sales Order -> Delivery Note with stock effects."""
    tenant_id = pilot["tenant_id"]
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")
    manager = app_for_role(pilot["users"], "Sales Manager")
    admin_app = app_for_role(pilot["users"], "Tenant Admin")

    quotation = await create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "currency_code": "USD",
            "lines": [{"item": masters["item_a"]["id"], "qty": "3"}],
        },
    )
    # The rate defaulted from the price list; header totals are exact.
    assert quotation["lines"][0]["rate"] == "42.50"
    assert quotation["lines"][0]["amount"] == "127.50"
    assert quotation["grand_total"] == "127.50"

    quotation = await accept_quotation(seller, quotation)

    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()
    assert order["customer"] == masters["customer"]["id"]
    assert order["source_quotation"] == quotation["id"]
    assert order["grand_total"] == "127.50"

    submitted = await transition(seller, ORDER, order["id"], "submit", order["version"])
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "To Deliver"

    made_note = await api_request(
        seller,
        "POST",
        MAKE_DELIVERY.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert made_note.status_code == 201, made_note.text
    note = made_note.json()
    assert note["sales_order"] == order["id"]
    assert note["grand_total"] == "127.50"

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        before = await ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        shipped = await transition(seller, DELIVERY, note["id"], "submit", note["version"])
        assert shipped.status_code == 200, shipped.text
        assert shipped.json()["stock_entry"] is not None
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_a"]["id"]
        ) == Decimal("7")
        after = await ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        assert len(after) == len(before) + 1

        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "Completed"

        cancelled = await transition(
            seller, DELIVERY, note["id"], "cancel", shipped.json()["version"]
        )
        # Sellers submit their notes but hold no DeliveryNote cancel grant.
        assert cancelled.status_code == 403, cancelled.text
        reread_note = await api_request(manager, "GET", f"/api/v1/resource/{DELIVERY}/{note['id']}")
        # Sales Manager holds DeliveryNote cancel and Stock Manager holds
        # the StockEntry cancel the reversal needs, so this user (both
        # grants) reverses the posted stock.
        cancelled = await transition(
            manager, DELIVERY, note["id"], "cancel", reread_note.json()["version"]
        )
        assert cancelled.status_code == 200, cancelled.text
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_a"]["id"]
        ) == Decimal("10")
    finally:
        await admin.close()


async def test_pilot_stock_user_cannot_submit_sales(pilot: dict[str, Any]) -> None:
    """A Stock-User-only user holds read on quotations and orders, nothing more."""
    masters = pilot["masters"]
    stock_only = app_for_role(pilot["users"], "Stock User")
    seller = app_for_role(pilot["users"], "Sales User")

    refused = await api_request(
        stock_only,
        "POST",
        f"/api/v1/resource/{QUOTATION}",
        json={
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": masters["item_a"]["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert refused.status_code == 403, refused.text

    quotation = await create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": masters["item_a"]["id"], "qty": "1", "rate": "10"}],
        },
    )
    quotation = await accept_quotation(seller, quotation)
    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()

    denied = await transition(stock_only, ORDER, order["id"], "submit", order["version"])
    assert denied.status_code == 403, denied.text


async def test_pilot_sales_flows_are_cross_tenant_404(pilot: dict[str, Any]) -> None:
    """Another tenant's quotation and order read as 404 on both flow actions."""
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")
    stranger = app_for_role(pilot["other"]["users"], "Tenant Admin")

    quotation = await create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": masters["item_a"]["id"], "qty": "1", "rate": "10"}],
        },
    )
    assert (
        await api_request(stranger, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    ).status_code == 404
    assert (
        await api_request(
            stranger,
            "POST",
            MAKE_DELIVERY.format(id=quotation["id"]),
            json={"warehouse": masters["warehouse"]["id"]},
        )
    ).status_code == 404
    assert (
        await api_request(stranger, "GET", f"/api/v1/resource/{QUOTATION}/{quotation['id']}")
    ).status_code == 404


async def test_pilot_over_delivery_is_refused_without_posting(pilot: dict[str, Any]) -> None:
    """Delivering more than is stocked is refused at submit; the ledger is untouched."""
    tenant_id = pilot["tenant_id"]
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")
    admin_app = app_for_role(pilot["users"], "Tenant Admin")

    quotation = await create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": masters["item_a"]["id"], "qty": "50", "rate": "10"}],
        },
    )
    quotation = await accept_quotation(seller, quotation)
    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()
    submitted = await transition(seller, ORDER, order["id"], "submit", order["version"])
    assert submitted.status_code == 200, submitted.text

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        before = await ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        made_note = await api_request(
            seller,
            "POST",
            MAKE_DELIVERY.format(id=order["id"]),
            json={"warehouse": masters["warehouse"]["id"]},
        )
        # The draft carries the full 50; the submit must refuse (only 10 on hand).
        assert made_note.status_code == 201, made_note.text
        note = made_note.json()
        refused = await transition(seller, DELIVERY, note["id"], "submit", note["version"])
        assert refused.status_code == 400, refused.text
        assert await ledger_rows(admin, tenant_id, masters["item_a"]["id"]) == before
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_a"]["id"]
        ) == Decimal("10")
        # The refused draft cleans up; the order is still open.
        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "To Deliver"
    finally:
        await admin.close()
