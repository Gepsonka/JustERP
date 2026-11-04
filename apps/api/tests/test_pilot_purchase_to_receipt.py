"""Pilot purchase-to-receipt flow (issue #58, Phase 2 exit criterion).

End-to-end coverage through the real HTTP API on the pilot tenant:

Purchase Order (Purchase User) -> Submit for Approval (waits in Pending
Approval) -> Approve (Purchase Manager for small orders, Director above
the threshold) -> ``make-receipt`` -> Purchase Receipt submit (stock
rises, order Completes) -> cancel the receipt as Purchase Manager
(reversal posts, the bin is restored and the order reopens).

Negatives: ``make-receipt`` before approval is refused; over-receipt
is refused at ``make-receipt`` and at submit; Purchase User cannot
Approve; another tenant's order reads as 404.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from pilot_fixture import (
    ADMIN_DSN,
    api_request,
    app_for_role,
    bin_qty,
    create,
    ledger_rows,
    pilot_tenant,
    transition,
)

pytestmark = pytest.mark.db

ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"

MAKE_RECEIPT = "/api/v1/purchasing/orders/{id}/make-receipt"


@pytest_asyncio.fixture
async def pilot() -> Any:
    """One pilot tenant with masters seeded (function-scoped, deleted after)."""
    async with pilot_tenant("ptr") as data:
        yield data


async def _seed_order(
    app: Any, masters: dict[str, dict[str, Any]], qty: str = "10", rate: str = "100"
) -> dict[str, Any]:
    return await create(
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
    buyer = app_for_role(pilot["users"], "Purchase User")
    manager = app_for_role(pilot["users"], "Purchase Manager")
    admin_app = app_for_role(pilot["users"], "Tenant Admin")

    order = await _seed_order(buyer, masters)
    assert order["subtotal"] == "1000.00"
    assert order["grand_total"] == "1000.00"
    assert order["workflow_state"] == "Draft"
    assert order["status"] == "Draft"

    pending = await transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    assert pending.json()["workflow_state"] == "Pending Approval"

    approved = await transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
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
    receipt = made.json()["receipt"]
    receipt_id = receipt["id"]

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_b"]["id"]
        ) == Decimal("0")
        rows_before = await ledger_rows(admin, tenant_id, masters["item_b"]["id"])
        submitted = await transition(manager, RECEIPT, receipt_id, "submit", receipt["version"])
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["stock_entry"] is not None
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_b"]["id"]
        ) == Decimal("10")
        assert (
            len(await ledger_rows(admin, tenant_id, masters["item_b"]["id"]))
            == len(rows_before) + 1
        )

        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "Completed"

        # The buyer holds no cancel grant on receipts; the manager holds
        # the receipt cancel and the Stock Manager stock-entry cancel the
        # reversal needs, so the manager reverses.
        denied = await transition(buyer, RECEIPT, receipt_id, "cancel", submitted.json()["version"])
        assert denied.status_code == 403, denied.text
        reread_receipt = await api_request(
            manager, "GET", f"/api/v1/resource/{RECEIPT}/{receipt_id}"
        )
        cancelled = await transition(
            manager, RECEIPT, receipt_id, "cancel", reread_receipt.json()["version"]
        )
        assert cancelled.status_code == 200, cancelled.text
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_b"]["id"]
        ) == Decimal("0")
        # The reversal appends (never edits): one receipt post plus one
        # reversal row, and the completed order reopens to To Receive.
        reopened = await ledger_rows(admin, tenant_id, masters["item_b"]["id"])
        assert len(reopened) == len(rows_before) + 2
        reversals = [row for row in reopened if row["is_reversal"]]
        assert len(reversals) == 1
        assert reversals[0]["reversal_of"] is not None
        reread = await api_request(admin_app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert reread.json()["status"] == "To Receive"
    finally:
        await admin.close()


async def test_pilot_big_order_needs_director(pilot: dict[str, Any]) -> None:
    """Orders above the threshold approve through the Director, not the manager."""
    masters = pilot["masters"]
    buyer = app_for_role(pilot["users"], "Purchase User")
    manager = app_for_role(pilot["users"], "Purchase Manager")
    director = app_for_role(pilot["users"], "Director")

    order = await _seed_order(buyer, masters, qty="100", rate="1200")
    assert order["grand_total"] == "120000.00"
    pending = await transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    version = pending.json()["version"]

    refused = await transition(manager, ORDER, order["id"], "Approve", version)
    assert refused.status_code == 400, refused.text
    assert "does not meet the condition for 'Approve'" in refused.text

    approved = await transition(director, ORDER, order["id"], "Approve (Director)", version)
    assert approved.status_code == 200, approved.text
    assert approved.json()["workflow_state"] == "Approved"


async def test_pilot_purchase_user_cannot_approve(pilot: dict[str, Any]) -> None:
    """The buyer can submit for approval but holds no Approve grant."""
    masters = pilot["masters"]
    buyer = app_for_role(pilot["users"], "Purchase User")
    manager = app_for_role(pilot["users"], "Purchase Manager")

    order = await _seed_order(buyer, masters)
    pending = await transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text

    denied = await transition(buyer, ORDER, order["id"], "Approve", pending.json()["version"])
    assert denied.status_code == 403, denied.text

    approved = await transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text


async def test_pilot_make_receipt_needs_approval(pilot: dict[str, Any]) -> None:
    """A draft order cannot receive: ``make-receipt`` needs Approved."""
    masters = pilot["masters"]
    buyer = app_for_role(pilot["users"], "Purchase User")
    manager = app_for_role(pilot["users"], "Purchase Manager")

    order = await _seed_order(buyer, masters)
    refused = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert refused.status_code == 400, refused.text
    assert "only approved orders receive" in refused.text


async def test_pilot_over_receipt_is_refused(pilot: dict[str, Any]) -> None:
    """Requesting more than is open is refused at make and at submit."""
    masters = pilot["masters"]
    buyer = app_for_role(pilot["users"], "Purchase User")
    manager = app_for_role(pilot["users"], "Purchase Manager")

    order = await _seed_order(buyer, masters)
    pending = await transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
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
    assert "only 10 is still open" in refused.text

    receipt = await create(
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
    submit = await transition(manager, RECEIPT, receipt["id"], "submit", receipt["version"])
    assert submit.status_code == 400, submit.text


async def test_pilot_concurrent_receipts_serialize(pilot: dict[str, Any]) -> None:
    """Two receipts racing the last units: exactly one submits, one is refused."""
    tenant_id = pilot["tenant_id"]
    masters = pilot["masters"]
    buyer = app_for_role(pilot["users"], "Purchase User")
    manager = app_for_role(pilot["users"], "Purchase Manager")

    order = await _seed_order(buyer, masters)
    pending = await transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text
    line_id = approved.json()["lines"][0]["id"]
    first = await create(
        manager,
        RECEIPT,
        {
            "supplier": masters["supplier"]["id"],
            "purchase_order": order["id"],
            "posting_date": "2026-03-06",
            "warehouse": masters["warehouse"]["id"],
            "lines": [
                {"item": masters["item_b"]["id"], "qty": "6", "purchase_order_line": line_id}
            ],
        },
    )
    second = await create(
        manager,
        RECEIPT,
        {
            "supplier": masters["supplier"]["id"],
            "purchase_order": order["id"],
            "posting_date": "2026-03-06",
            "warehouse": masters["warehouse"]["id"],
            "lines": [
                {"item": masters["item_b"]["id"], "qty": "6", "purchase_order_line": line_id}
            ],
        },
    )
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # Both submits fly together: the per-order row lock serializes
        # them, so exactly one posts 6 and the other is refused.
        first_done, second_done = await asyncio.gather(
            transition(manager, RECEIPT, first["id"], "submit", first["version"]),
            transition(manager, RECEIPT, second["id"], "submit", second["version"]),
        )
        assert {first_done.status_code, second_done.status_code} == {200, 400}, (
            first_done.text,
            second_done.text,
        )
        refused = second_done if first_done.status_code == 200 else first_done
        assert "is still open" in refused.text
        assert await bin_qty(
            admin, tenant_id, masters["warehouse"]["id"], masters["item_b"]["id"]
        ) == Decimal("6")
    finally:
        await admin.close()


async def test_pilot_make_receipt_is_cross_tenant_404(pilot: dict[str, Any]) -> None:
    """Another tenant's order reads as 404 on make-receipt."""
    masters = pilot["masters"]
    buyer = app_for_role(pilot["users"], "Purchase User")
    manager = app_for_role(pilot["users"], "Purchase Manager")
    stranger = app_for_role(pilot["other"]["users"], "Tenant Admin")

    order = await _seed_order(buyer, masters)
    pending = await transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text

    assert (
        await api_request(
            stranger,
            "POST",
            MAKE_RECEIPT.format(id=order["id"]),
            json={"warehouse": masters["warehouse"]["id"]},
        )
    ).status_code == 404
