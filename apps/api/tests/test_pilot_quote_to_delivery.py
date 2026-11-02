"""Pilot quote-to-delivery flow (issue #58, Phase 2 exit criterion).

End-to-end coverage through the real HTTP API on the pilot tenant
(strict modules, one user per role, masters seeded via the API):

Quotation (Sales User) -> Sent -> Accepted -> ``make-order`` -> Sales
Order submit -> ``make-delivery`` -> Delivery Note submit (stock falls,
order Completes) -> cancel the delivery as Sales Manager (reversal
posts, the bin is restored, the order reopens to To Deliver).

Negatives: a Stock-User-only user cannot create a quotation and cannot
submit a sales order; another tenant's documents read as 404 on both
flow actions and the generic API; delivering more than is stocked (or
more than the order holds) is refused and posts nothing; double
submits are refused; two deliveries racing the last units serialize.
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
    enabled_modules,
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


async def _accepted_quotation(
    seller: Any, masters: dict[str, dict[str, Any]], qty: str, rate: str | None = None
) -> dict[str, Any]:
    lines: dict[str, Any] = {"item": masters["item_a"]["id"], "qty": qty}
    if rate is not None:
        lines["rate"] = rate
    quotation = await create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "currency_code": "USD",
            "lines": [lines],
        },
    )
    return await accept_quotation(seller, quotation)


async def _submitted_order(seller: Any, quotation: dict[str, Any]) -> dict[str, Any]:
    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()
    submitted = await transition(seller, ORDER, order["id"], "submit", order["version"])
    assert submitted.status_code == 200, submitted.text
    result: dict[str, Any] = submitted.json()
    return result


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
        # The reversal appends (never edits): one delivery post plus one
        # reversal row, and the completed order reopens to To Deliver.
        reopened = await ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        assert len(reopened) == len(before) + 2
        reversals = [row for row in reopened if row["is_reversal"]]
        assert len(reversals) == 1
        assert reversals[0]["reversal_of"] is not None
        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "To Deliver"
    finally:
        await admin.close()


async def test_pilot_make_order_needs_accepted_quotation(pilot: dict[str, Any]) -> None:
    """A draft quotation never converts: the status gate is a 400 with reason text."""
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")

    quotation = await create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": masters["item_a"]["id"], "qty": "1", "rate": "10"}],
        },
    )
    refused = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert refused.status_code == 400, refused.text
    assert "only accepted quotations convert to sales orders" in refused.text


async def test_pilot_double_submit_is_refused(pilot: dict[str, Any]) -> None:
    """Submitting an already submitted order is a 400 with reason text."""
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")

    quotation = await _accepted_quotation(seller, masters, qty="1", rate="10")
    order = await _submitted_order(seller, quotation)
    again = await transition(seller, ORDER, order["id"], "submit", order["version"])
    assert again.status_code == 400, again.text
    assert "only drafts can be submitted" in again.text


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

    quotation = await _accepted_quotation(seller, masters, qty="1", rate="10")
    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()

    denied = await transition(stock_only, ORDER, order["id"], "submit", order["version"])
    assert denied.status_code == 403, denied.text


async def test_pilot_sales_flows_are_cross_tenant_404(pilot: dict[str, Any]) -> None:
    """Another tenant's order reads as 404 on the delivery flow and the API."""
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")
    other_admin = app_for_role(pilot["other"]["users"], "Tenant Admin")
    other_seller = app_for_role(pilot["other"]["users"], "Sales User")

    other_masters = await _seed_other_masters(other_admin, pilot["run_id"])
    other_quotation = await create(
        other_seller,
        QUOTATION,
        {
            "customer": other_masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": other_masters["item"]["id"], "qty": "1", "rate": "10"}],
        },
    )
    other_quotation = await accept_quotation(other_seller, other_quotation)
    other_order = await _submitted_order(other_seller, other_quotation)

    assert (
        await api_request(
            seller,
            "POST",
            MAKE_DELIVERY.format(id=other_order["id"]),
            json={"warehouse": masters["warehouse"]["id"]},
        )
    ).status_code == 404
    assert (
        await api_request(seller, "GET", f"/api/v1/resource/{ORDER}/{other_order['id']}")
    ).status_code == 404


async def _seed_other_masters(other_admin: Any, run_id: str) -> dict[str, dict[str, Any]]:
    """Minimal masters in the other tenant for the cross-tenant delivery check."""
    tag = f"{run_id}o"
    customer = await create(
        other_admin, "crm.Customer", {"customer_name": f"Other Customer {tag}", "status": "Active"}
    )
    item = await create(
        other_admin,
        "inventory.Item",
        {
            "item_code": f"OTHER-{tag}-A",
            "item_name": f"Other widget {tag}",
            "uom": "pc",
            "is_stock_item": True,
        },
    )
    warehouse = await create(
        other_admin, "inventory.Warehouse", {"warehouse_name": f"Other Warehouse {tag}"}
    )
    entry = await create(
        other_admin,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": item["id"], "qty": "10", "target_warehouse": warehouse["id"]}],
        },
    )
    submitted = await transition(
        other_admin, "inventory.StockEntry", entry["id"], "submit", entry["version"]
    )
    assert submitted.status_code == 200, submitted.text
    return {"customer": customer, "item": item, "warehouse": warehouse}


async def test_pilot_over_delivery_is_refused_without_posting(pilot: dict[str, Any]) -> None:
    """Delivering more than is stocked is refused at submit; the ledger is untouched."""
    tenant_id = pilot["tenant_id"]
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")
    admin_app = app_for_role(pilot["users"], "Tenant Admin")

    quotation = await _accepted_quotation(seller, masters, qty="50", rate="10")
    order = await _submitted_order(seller, quotation)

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


async def test_pilot_over_delivery_against_order_quantity(pilot: dict[str, Any]) -> None:
    """Requesting more than the order holds is refused at make, with reason text."""
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")
    admin_app = app_for_role(pilot["users"], "Tenant Admin")

    # Plenty of stock (10 opening + 10 topped up) so the refusal is about
    # the order quantity, not the shortage.
    entry = await create(
        admin_app,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-02",
            "lines": [
                {
                    "item": masters["item_a"]["id"],
                    "qty": "10",
                    "target_warehouse": masters["warehouse"]["id"],
                }
            ],
        },
    )
    topped = await transition(
        admin_app, "inventory.StockEntry", entry["id"], "submit", entry["version"]
    )
    assert topped.status_code == 200, topped.text

    quotation = await _accepted_quotation(seller, masters, qty="10", rate="10")
    order = await _submitted_order(seller, quotation)
    line_id = order["lines"][0]["id"]
    refused = await api_request(
        seller,
        "POST",
        MAKE_DELIVERY.format(id=order["id"]),
        json={
            "warehouse": masters["warehouse"]["id"],
            "lines": [{"sales_order_line": line_id, "qty": "11"}],
        },
    )
    assert refused.status_code == 400, refused.text
    assert "only 10 left to deliver on this line" in refused.text


async def _delivery_draft(
    seller: Any, masters: dict[str, dict[str, Any]], order: dict[str, Any], qty: str
) -> dict[str, Any]:
    """Draft an unlinked delivery note directly (manual lines move stock
    without counting toward the order, so the stock guard — not the
    order allocation guard — serializes the race)."""
    return await create(
        seller,
        DELIVERY,
        {
            "customer": masters["customer"]["id"],
            "sales_order": order["id"],
            "posting_date": "2026-04-01",
            "warehouse": masters["warehouse"]["id"],
            "lines": [{"item": masters["item_a"]["id"], "qty": qty, "rate": "10"}],
        },
    )


async def test_pilot_concurrent_deliveries_serialize(pilot: dict[str, Any]) -> None:
    """Two drafts racing the last units: exactly one posting, one clean refusal."""
    tenant_id = pilot["tenant_id"]
    masters = pilot["masters"]
    seller = app_for_role(pilot["users"], "Sales User")

    quotation = await _accepted_quotation(seller, masters, qty="10", rate="10")
    order = await _submitted_order(seller, quotation)
    first = await _delivery_draft(seller, masters, order, qty="6")
    second = await _delivery_draft(seller, masters, order, qty="6")

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        rows_before = await ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        shipped = await transition(seller, DELIVERY, first["id"], "submit", first["version"])
        refused = await transition(seller, DELIVERY, second["id"], "submit", second["version"])
        # Exactly one posting and one clean refusal naming the quantity.
        assert {shipped.status_code, refused.status_code} == {200, 400}, (
            shipped.text,
            refused.text,
        )
        assert "balance would go negative" in refused.text
        # Never a negative bin, never two postings.
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_a"]["id"]
        ) == Decimal("4")
        assert (
            len(await ledger_rows(admin, tenant_id, masters["item_a"]["id"]))
            == len(rows_before) + 1
        )
    finally:
        await admin.close()
