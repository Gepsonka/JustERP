"""Pilot combined scenario: buy stock, then sell it (issue #58).

Buys ``item_b`` through the approved purchase flow (bin 0 -> 10),
sells 4 through the quote-to-delivery flow (bin 10 -> 6), and asserts
the final balance plus the append-only ledger: the API refuses writes
to ledger rows and direct SQL UPDATE/DELETE fails at the database
level for every role.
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
    api_request,
    app_for,
    cleanup_pilot_tenant,
    enable_pilot_modules,
    make_pilot_tenant,
    seed_pilot_masters,
)

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"
LEDGER = "inventory.StockLedgerEntry"

MAKE_ORDER = "/api/v1/sales/quotations/{id}/make-order"
MAKE_DELIVERY = "/api/v1/sales/orders/{id}/make-delivery"
MAKE_RECEIPT = "/api/v1/purchasing/orders/{id}/make-receipt"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _transition(
    app: Any, entity: str, document_id: str, action: str, version: int, **extra: Any
) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{document_id}/actions/{action}",
        json={"version": version, **extra},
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


@pytest_asyncio.fixture
async def pilot() -> Any:
    """One pilot tenant with masters seeded (function-scoped, deleted after)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_pilot_tenant(admin, f"cmb-{uuid.uuid4().hex[:6]}")
    tenant_id = shop["tenant_id"]
    await enable_pilot_modules(admin, tenant_id)
    admin_app = app_for(shop["users"]["Tenant Admin"], ("Tenant Admin",))
    run_id = uuid.uuid4().hex[:6]
    masters = await seed_pilot_masters(admin_app, run_id)
    data: dict[str, Any] = {
        "tenant_id": tenant_id,
        "users": shop["users"],
        "masters": masters,
    }
    try:
        yield data
    finally:
        try:
            await cleanup_pilot_tenant(
                admin, tenant_id, [v["user_id"] for v in shop["users"].values()]
            )
        finally:
            await admin.close()


async def test_pilot_buy_then_sell_keeps_the_bin_and_ledger(pilot: dict[str, Any]) -> None:
    """Buy 10, sell 4: the bin ends at 6 and the ledger stays append-only."""
    tenant_id: UUID = pilot["tenant_id"]
    masters = pilot["masters"]
    buyer = app_for(pilot["users"]["Purchase User"], ("Purchase User", "Stock User"))
    purchase_manager = app_for(
        pilot["users"]["Purchase Manager"], ("Purchase Manager", "Purchase User", "Stock User")
    )
    seller = app_for(pilot["users"]["Sales User"], ("Sales User", "Stock User"))
    admin_app = app_for(pilot["users"]["Tenant Admin"], ("Tenant Admin",))
    item_id = masters["item_b"]["id"]
    warehouse_id = masters["warehouse"]["id"]

    # Buy: PO for 10, approve, receive.
    order = await _create(
        buyer,
        PORDER,
        {
            "supplier": masters["supplier"]["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": item_id, "qty": "10", "rate": "20"}],
        },
    )
    pending = await _transition(buyer, PORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await _transition(
        purchase_manager, PORDER, order["id"], "Approve", pending.json()["version"]
    )
    assert approved.status_code == 200, approved.text
    made = await api_request(
        purchase_manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": warehouse_id},
    )
    assert made.status_code == 201, made.text
    receipt_id = made.json()["receipt"]["id"]
    submitted_receipt = await _transition(purchase_manager, RECEIPT, receipt_id, "submit", 1)
    assert submitted_receipt.status_code == 200, submitted_receipt.text

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await _bin_qty(admin, tenant_id, warehouse_id, item_id) == Decimal("10")

        # Sell: quote 4 at the seeded price, convert, deliver.
        quotation = await _create(
            seller,
            QUOTATION,
            {
                "customer": masters["customer"]["id"],
                "valid_until": "2027-06-30",
                "lines": [{"item": item_id, "qty": "4"}],
            },
        )
        assert quotation["lines"][0]["rate"] == "15.00"
        for status in ("Sent", "Accepted"):
            response = await api_request(
                seller,
                "PATCH",
                f"/api/v1/resource/{QUOTATION}/{quotation['id']}",
                json={"version": quotation["version"], "status": status},
            )
            assert response.status_code == 200, response.text
            quotation = response.json()
        made_order = await api_request(
            seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={}
        )
        assert made_order.status_code == 201, made_order.text
        sales_order = made_order.json()
        submitted_order = await _transition(
            seller, ORDER, sales_order["id"], "submit", sales_order["version"]
        )
        assert submitted_order.status_code == 200, submitted_order.text
        made_note = await api_request(
            seller,
            "POST",
            MAKE_DELIVERY.format(id=sales_order["id"]),
            json={"warehouse": warehouse_id},
        )
        assert made_note.status_code == 201, made_note.text
        note = made_note.json()
        shipped = await _transition(seller, DELIVERY, note["id"], "submit", note["version"])
        assert shipped.status_code == 200, shipped.text

        assert await _bin_qty(admin, tenant_id, warehouse_id, item_id) == Decimal("6")

        # The ledger is append-only: the API refuses writes and the
        # database trigger rejects UPDATE/DELETE for every role.
        ledger_id = await admin.fetchval(
            "SELECT id FROM inventory.stock_ledger_entry"
            " WHERE tenant_id = $1 AND item = $2 LIMIT 1",
            tenant_id,
            UUID(item_id),
        )
        assert ledger_id is not None
        denied_patch = await api_request(
            admin_app,
            "PATCH",
            f"/api/v1/resource/{LEDGER}/{ledger_id}",
            json={"version": 1, "qty": "999"},
        )
        assert denied_patch.status_code in (400, 403), denied_patch.text
        denied_delete = await api_request(
            admin_app, "DELETE", f"/api/v1/resource/{LEDGER}/{ledger_id}", json={"version": 1}
        )
        assert denied_delete.status_code in (400, 403, 404), denied_delete.text

        import asyncpg as _asyncpg

        try:
            await admin.execute(
                "UPDATE inventory.stock_ledger_entry SET qty = 999 WHERE id = $1", ledger_id
            )
        except _asyncpg.PostgresError as exc:
            assert "append-only" in str(exc), str(exc)
        else:
            raise AssertionError("ledger UPDATE should have been refused")

        try:
            await admin.execute("DELETE FROM inventory.stock_ledger_entry WHERE id = $1", ledger_id)
        except _asyncpg.PostgresError as exc:
            assert "append-only" in str(exc), str(exc)
        else:
            raise AssertionError("ledger DELETE should have been refused")

        # The failed writes posted nothing: the bin still reads 6.
        assert await _bin_qty(admin, tenant_id, warehouse_id, item_id) == Decimal("6")
    finally:
        await admin.close()
