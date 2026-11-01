"""Pilot quote-to-delivery flow (issue #58, Phase 2 exit criterion).

End-to-end coverage through the real HTTP API on the pilot tenant
(strict modules, one user per role, masters seeded via the API):

Quotation (Sales User) -> Sent -> Accepted -> ``make-order`` -> Sales
Order submit -> ``make-delivery`` -> Delivery Note submit (stock falls,
order Completes) -> cancel the delivery (reversal posts, the bin is
restored).

Negatives: a Stock-User-only user cannot create a quotation and cannot
submit a sales order; another tenant's documents read as 404 on both
flow actions and the generic API; delivering more than is stocked is
refused and posts nothing.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from pilot_fixture import (
    ADMIN_DSN,
    PILOT_MODULES,
    api_request,
    app_for,
    cleanup_pilot_tenant,
    enable_pilot_modules,
    enabled_modules,
    make_pilot_tenant,
    seed_pilot_masters,
)

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
CUSTOMER = "crm.Customer"

MAKE_ORDER = "/api/v1/sales/quotations/{id}/make-order"
MAKE_DELIVERY = "/api/v1/sales/orders/{id}/make-delivery"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _patch(app: Any, entity: str, doc_id: str, version: int, values: dict[str, Any]) -> Any:
    return await api_request(
        app, "PATCH", f"/api/v1/resource/{entity}/{doc_id}", json={"version": version, **values}
    )


async def _submit(app: Any, entity: str, doc_id: str, version: int = 1) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}/{doc_id}/actions/submit", json={"version": version}
    )


async def _cancel(app: Any, entity: str, doc_id: str, version: int) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}/{doc_id}/actions/cancel", json={"version": version}
    )


async def _bin_qty(
    admin: asyncpg.Connection, tenant_id: UUID, warehouse_id: str, item_id: str
) -> Decimal:
    total = await admin.fetchval(
        "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
        " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3",
        tenant_id,
        UUID(warehouse_id),
        UUID(item_id),
    )
    return Decimal(str(total))


async def _ledger_rows(admin: asyncpg.Connection, tenant_id: UUID, item_id: str) -> list[Any]:
    rows = await admin.fetch(
        "SELECT id, qty FROM inventory.stock_ledger_entry"
        " WHERE tenant_id = $1 AND item = $2 ORDER BY created_at",
        tenant_id,
        UUID(item_id),
    )
    return list(rows)


@pytest_asyncio.fixture
async def pilot() -> Any:
    """One pilot tenant with masters seeded (function-scoped, deleted after)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_pilot_tenant(admin, f"qtd-{uuid.uuid4().hex[:6]}")
    tenant_id = shop["tenant_id"]
    await enable_pilot_modules(admin, tenant_id)
    other = await make_pilot_tenant(
        admin, f"other-{uuid.uuid4().hex[:6]}", slug_prefix="pilot-other"
    )
    await enable_pilot_modules(admin, other["tenant_id"])
    admin_app = app_for(shop["users"]["Tenant Admin"], ("Tenant Admin",))
    run_id = uuid.uuid4().hex[:6]
    masters = await seed_pilot_masters(admin_app, run_id)
    data: dict[str, Any] = {
        "tenant_id": tenant_id,
        "users": shop["users"],
        "other": other,
        "masters": masters,
        "run_id": run_id,
    }
    try:
        yield data
    finally:
        try:
            await cleanup_pilot_tenant(
                admin, tenant_id, [v["user_id"] for v in shop["users"].values()]
            )
            await cleanup_pilot_tenant(
                admin, other["tenant_id"], [v["user_id"] for v in other["users"].values()]
            )
        finally:
            await admin.close()


async def test_pilot_enables_exactly_the_pilot_modules(pilot: dict[str, Any]) -> None:
    """Strict enablement: exactly crm/masterdata/inventory/sales/purchasing."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await enabled_modules(admin, pilot["tenant_id"]) == sorted(PILOT_MODULES)
        # The inventory on_install hook ran through the activation service:
        # every pilot tenant starts with a Main warehouse.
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
    seller = app_for(pilot["users"]["Sales User"], ("Sales User", "Stock User"))
    admin_app = app_for(pilot["users"]["Tenant Admin"], ("Tenant Admin",))

    quotation = await _create(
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

    for status in ("Sent", "Accepted"):
        response = await _patch(
            seller, QUOTATION, quotation["id"], quotation["version"], {"status": status}
        )
        assert response.status_code == 200, response.text
        quotation = response.json()
    assert quotation["status"] == "Accepted"

    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()
    assert order["customer"] == masters["customer"]["id"]
    assert order["source_quotation"] == quotation["id"]
    assert order["grand_total"] == "127.50"

    submitted = await _submit(seller, ORDER, order["id"], version=order["version"])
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
        before = await _ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        shipped = await _submit(seller, DELIVERY, note["id"], version=note["version"])
        assert shipped.status_code == 200, shipped.text
        assert shipped.json()["stock_entry"] is not None
        assert await _bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_a"]["id"]
        ) == Decimal("7")
        after = await _ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        assert len(after) == len(before) + 1

        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "Completed"

        cancelled = await _cancel(seller, DELIVERY, note["id"], version=shipped.json()["version"])
        # Sellers submit their notes; cancelling needs a stock manager's
        # entry grant (the note cancel reverses the posted stock entry).
        assert cancelled.status_code == 403, cancelled.text
        reread_note = await api_request(
            admin_app, "GET", f"/api/v1/resource/{DELIVERY}/{note['id']}"
        )
        cancelled = await _cancel(
            admin_app, DELIVERY, note["id"], version=reread_note.json()["version"]
        )
        assert cancelled.status_code == 200, cancelled.text
        assert await _bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_a"]["id"]
        ) == Decimal("10")
    finally:
        await admin.close()


async def test_pilot_stock_user_cannot_submit_sales(pilot: dict[str, Any]) -> None:
    """A Stock-User-only user holds read on quotations and orders, nothing more."""
    masters = pilot["masters"]
    stock_only = app_for(pilot["users"]["Stock User"], ("Stock User",))
    seller = app_for(pilot["users"]["Sales User"], ("Sales User", "Stock User"))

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

    quotation = await _create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": masters["item_a"]["id"], "qty": "1", "rate": "10"}],
        },
    )
    for status in ("Sent", "Accepted"):
        response = await _patch(
            seller, QUOTATION, quotation["id"], quotation["version"], {"status": status}
        )
        assert response.status_code == 200, response.text
        quotation = response.json()
    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()

    denied = await _submit(stock_only, ORDER, order["id"], version=order["version"])
    assert denied.status_code == 403, denied.text


async def test_pilot_sales_flows_are_cross_tenant_404(pilot: dict[str, Any]) -> None:
    """Another tenant's quotation and order read as 404 on both flow actions."""
    masters = pilot["masters"]
    seller = app_for(pilot["users"]["Sales User"], ("Sales User", "Stock User"))
    stranger = app_for(pilot["other"]["users"]["Tenant Admin"], ("Tenant Admin",))

    quotation = await _create(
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
    seller = app_for(pilot["users"]["Sales User"], ("Sales User", "Stock User"))
    admin_app = app_for(pilot["users"]["Tenant Admin"], ("Tenant Admin",))

    quotation = await _create(
        seller,
        QUOTATION,
        {
            "customer": masters["customer"]["id"],
            "valid_until": "2027-06-30",
            "lines": [{"item": masters["item_a"]["id"], "qty": "50", "rate": "10"}],
        },
    )
    for status in ("Sent", "Accepted"):
        response = await _patch(
            seller, QUOTATION, quotation["id"], quotation["version"], {"status": status}
        )
        assert response.status_code == 200, response.text
        quotation = response.json()
    made = await api_request(seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={})
    assert made.status_code == 201, made.text
    order = made.json()
    submitted = await _submit(seller, ORDER, order["id"], version=order["version"])
    assert submitted.status_code == 200, submitted.text

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        before = await _ledger_rows(admin, tenant_id, masters["item_a"]["id"])
        made_note = await api_request(
            seller,
            "POST",
            MAKE_DELIVERY.format(id=order["id"]),
            json={"warehouse": masters["warehouse"]["id"]},
        )
        # The draft carries the full 50; the submit must refuse (only 10 on hand).
        assert made_note.status_code == 201, made_note.text
        note = made_note.json()
        refused = await _submit(seller, DELIVERY, note["id"], version=note["version"])
        assert refused.status_code == 400, refused.text
        assert await _ledger_rows(admin, tenant_id, masters["item_a"]["id"]) == before
        assert await _bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_a"]["id"]
        ) == Decimal("10")
        # The refused draft cleans up; the order is still open.
        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "To Deliver"
    finally:
        await admin.close()
