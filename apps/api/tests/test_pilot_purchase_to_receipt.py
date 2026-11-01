"""Pilot purchase-to-receipt flow (issue #58, Phase 2 exit criterion).

End-to-end coverage through the real HTTP API on the pilot tenant:

Purchase Order (Purchase User) -> Submit for Approval (waits in Pending
Approval) -> Approve (Purchase Manager for small orders, Director above
the threshold) -> ``make-receipt`` -> Purchase Receipt submit (stock
rises, order Completes) -> cancel the receipt (reversal posts, the bin
is restored and the order reopens).

Negatives: over-receipt is refused at ``make-receipt`` and at submit;
another tenant's order reads as 404.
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

ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"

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
    shop = await make_pilot_tenant(admin, f"ptr-{uuid.uuid4().hex[:6]}")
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


async def _seed_order(
    app: Any, masters: dict[str, dict[str, Any]], qty: str = "10", rate: str = "100"
) -> dict[str, Any]:
    return await _create(
        app,
        ORDER,
        {
            "supplier": masters["supplier"]["id"],
            "order_date": "2026-03-01",
            "lines": [{"item": masters["item_b"]["id"], "qty": qty, "rate": rate}],
        },
    )


async def test_pilot_po_approval_receipt_end_to_end(pilot: dict[str, Any]) -> None:
    """Acceptance: pilot PO approval -> receipt posts stock -> cancel reverses."""
    tenant_id = pilot["tenant_id"]
    masters = pilot["masters"]
    buyer = app_for(pilot["users"]["Purchase User"], ("Purchase User", "Stock User"))
    manager = app_for(
        pilot["users"]["Purchase Manager"], ("Purchase Manager", "Purchase User", "Stock User")
    )
    admin_app = app_for(pilot["users"]["Tenant Admin"], ("Tenant Admin",))

    order = await _seed_order(buyer, masters)
    assert order["subtotal"] == "1000.00"
    assert order["grand_total"] == "1000.00"
    assert order["workflow_state"] == "Draft"
    assert order["status"] == "Draft"

    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    assert pending.json()["workflow_state"] == "Pending Approval"

    approved = await _transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text
    assert approved.json()["workflow_state"] == "Approved"
    assert approved.json()["status"] == "To Receive"

    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert made.status_code == 201, made.text
    receipt_id = made.json()["receipt"]["id"]

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await _bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_b"]["id"]
        ) == Decimal("0")
        submitted = await _transition(manager, RECEIPT, receipt_id, "submit", 1)
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["stock_entry"] is not None
        assert await _bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_b"]["id"]
        ) == Decimal("10")

        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "Completed"

        # The buyer holds no cancel grant on receipts; the manager holds
        # the receipt cancel but not the stock-entry cancel the reversal
        # needs, so the tenant admin reverses.
        denied = await _transition(
            buyer, RECEIPT, receipt_id, "cancel", submitted.json()["version"]
        )
        assert denied.status_code == 403, denied.text
        reread_receipt = await api_request(
            admin_app, "GET", f"/api/v1/resource/{RECEIPT}/{receipt_id}"
        )
        cancelled = await _transition(
            admin_app, RECEIPT, receipt_id, "cancel", reread_receipt.json()["version"]
        )
        assert cancelled.status_code == 200, cancelled.text
        assert await _bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_b"]["id"]
        ) == Decimal("0")
        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "To Receive"
    finally:
        await admin.close()


async def test_pilot_big_order_needs_director(pilot: dict[str, Any]) -> None:
    """Orders above the threshold approve through the Director, not the manager."""
    masters = pilot["masters"]
    buyer = app_for(pilot["users"]["Purchase User"], ("Purchase User", "Stock User"))
    manager = app_for(
        pilot["users"]["Purchase Manager"], ("Purchase Manager", "Purchase User", "Stock User")
    )
    director = app_for(pilot["users"]["Director"], ("Director",))

    order = await _seed_order(buyer, masters, qty="100", rate="1200")
    assert order["grand_total"] == "120000.00"
    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    version = pending.json()["version"]

    refused = await _transition(manager, ORDER, order["id"], "Approve", version)
    assert refused.status_code == 400, refused.text

    approved = await _transition(director, ORDER, order["id"], "Approve (Director)", version)
    assert approved.status_code == 200, approved.text
    assert approved.json()["workflow_state"] == "Approved"


async def test_pilot_over_receipt_is_refused(pilot: dict[str, Any]) -> None:
    """Requesting more than is open is refused at make and at submit."""
    masters = pilot["masters"]
    buyer = app_for(pilot["users"]["Purchase User"], ("Purchase User", "Stock User"))
    manager = app_for(
        pilot["users"]["Purchase Manager"], ("Purchase Manager", "Purchase User", "Stock User")
    )

    order = await _seed_order(buyer, masters)
    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await _transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text
    line_id = approved.json()["lines"][0]["id"]

    refused = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={
            "warehouse": masters["warehouse"]["id"],
            "lines": [{"purchase_order_line": line_id, "qty": "11"}],
        },
    )
    assert refused.status_code == 400, refused.text

    receipt = await _create(
        manager,
        RECEIPT,
        {
            "supplier": masters["supplier"]["id"],
            "purchase_order": order["id"],
            "posting_date": "2026-03-06",
            "warehouse": masters["warehouse"]["id"],
            "lines": [
                {
                    "item": masters["item_b"]["id"],
                    "qty": "99",
                    "purchase_order_line": line_id,
                }
            ],
        },
    )
    submit = await _transition(manager, RECEIPT, receipt["id"], "submit", receipt["version"])
    assert submit.status_code == 400, submit.text


async def test_pilot_make_receipt_is_cross_tenant_404(pilot: dict[str, Any]) -> None:
    """Another tenant's order reads as 404 on make-receipt."""
    masters = pilot["masters"]
    buyer = app_for(pilot["users"]["Purchase User"], ("Purchase User", "Stock User"))
    manager = app_for(
        pilot["users"]["Purchase Manager"], ("Purchase Manager", "Purchase User", "Stock User")
    )
    stranger = app_for(pilot["other"]["users"]["Tenant Admin"], ("Tenant Admin",))

    order = await _seed_order(buyer, masters)
    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await _transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text

    assert (
        await api_request(
            stranger,
            "POST",
            MAKE_RECEIPT.format(id=order["id"]),
            json={"warehouse": masters["warehouse"]["id"]},
        )
    ).status_code == 404
