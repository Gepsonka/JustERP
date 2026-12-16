"""Pilot combined scenario: buy stock, then sell it (issue #58).

Buys ``item_b`` through the approved purchase flow (bin 0 -> 10),
sells 4 through the quote-to-delivery flow (bin 10 -> 6), and asserts
the final balance plus the append-only ledger: the API refuses writes
to ledger rows (403, no write/delete grant for any role) and an UPDATE or
DELETE through the engine's data layer fails at the kernel's ledger rule.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import Table, TenantConnection, delete, update
from erp_core.kernel.catalog_hooks import reload_catalog_hooks
from erp_core.kernel.document_guards import DocumentRuleError
from pilot_fixture import (
    ADMIN_DSN,
    ENGINE_DSN,
    accept_quotation,
    api_request,
    app_for_role,
    bin_qty,
    create,
    pilot_tenant,
    transition,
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


@pytest_asyncio.fixture
async def pilot() -> Any:
    """One pilot tenant with masters seeded (function-scoped, deleted after)."""
    async with pilot_tenant("cmb", with_other=False) as data:
        yield data


async def test_pilot_buy_then_sell_keeps_the_bin_and_ledger(pilot: dict[str, Any]) -> None:
    """Buy 10, sell 4: the bin ends at 6 and the ledger stays append-only."""
    tenant_id: UUID = pilot["tenant_id"]
    masters = pilot["masters"]
    buyer = app_for_role(pilot["users"], "Purchase User")
    purchase_manager = app_for_role(pilot["users"], "Purchase Manager")
    seller = app_for_role(pilot["users"], "Sales User")
    admin_app = app_for_role(pilot["users"], "Tenant Admin")
    item_id = masters["item_b"]["id"]
    warehouse_id = masters["warehouse"]["id"]

    # Buy: PO for 10, approve, receive.
    order = await create(
        buyer,
        PORDER,
        {
            "supplier": masters["supplier"]["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": item_id, "qty": "10", "rate": "20"}],
        },
    )
    pending = await transition(buyer, PORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await transition(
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
    receipt = made.json()["receipt"]
    submitted_receipt = await transition(
        purchase_manager, RECEIPT, receipt["id"], "submit", receipt["version"]
    )
    assert submitted_receipt.status_code == 200, submitted_receipt.text

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await bin_qty(admin, tenant_id, warehouse_id, item_id) == Decimal(10)

        # Sell: quote 4 at the seeded price, convert, deliver.
        quotation = await create(
            seller,
            QUOTATION,
            {
                "customer": masters["customer"]["id"],
                "valid_until": "2027-06-30",
                "lines": [{"item": item_id, "qty": "4"}],
            },
        )
        assert quotation["lines"][0]["rate"] == "15.00"
        quotation = await accept_quotation(seller, quotation)
        made_order = await api_request(
            seller, "POST", MAKE_ORDER.format(id=quotation["id"]), json={}
        )
        assert made_order.status_code == 201, made_order.text
        sales_order = made_order.json()
        submitted_order = await transition(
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
        shipped = await transition(seller, DELIVERY, note["id"], "submit", note["version"])
        assert shipped.status_code == 200, shipped.text

        assert await bin_qty(admin, tenant_id, warehouse_id, item_id) == Decimal(6)

        # The ledger is append-only: the API refuses writes (no write or
        # delete grant on ledger rows for any role) and the database
        # trigger rejects UPDATE/DELETE as the engine role.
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
        assert denied_patch.status_code == 403, denied_patch.text
        denied_delete = await api_request(
            admin_app, "DELETE", f"/api/v1/resource/{LEDGER}/{ledger_id}", json={"version": 1}
        )
        assert denied_delete.status_code == 403, denied_delete.text

        engine = await asyncpg.connect(ENGINE_DSN)
        try:
            # Below the API, the data layer hits the kernel's append-only rule.
            await reload_catalog_hooks(engine)
            scoped = TenantConnection(engine, tenant_id)
            entries = Table("inventory.stock_ledger_entry", columns=("qty",), register=False)
            async with engine.transaction():
                with pytest.raises(DocumentRuleError) as refused:
                    await update(scoped, entries, ledger_id, {"qty": 999})
                assert "append-only" in refused.value.reason
            async with engine.transaction():
                with pytest.raises(DocumentRuleError) as refused:
                    await delete(scoped, entries, ledger_id)
                assert "append-only" in refused.value.reason
        finally:
            await engine.close()

        # The failed writes posted nothing: the bin still reads 6.
        assert await bin_qty(admin, tenant_id, warehouse_id, item_id) == Decimal(6)
    finally:
        await admin.close()
