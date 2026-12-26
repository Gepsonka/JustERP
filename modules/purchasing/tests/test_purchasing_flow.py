"""Purchase-to-receipt flow tests (issue #49, ARCHITECTURE.md §16).

End-to-end coverage through the real API: order totals are computed
server-side, the approval workflow routes on the 100000 threshold
(Purchase Manager at or below, Director above; Reject needs a
comment), `make-receipt` drafts full and partial receipts
(over-receipt refused), submitting a receipt posts stock and completes
the order, and cancelling reverses both. Stale versions conflict,
foreign roles are forbidden, and direct `workflow_state` writes are
refused.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_purchasing.hooks import lock_order
from purchasing_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

SUPPLIER = "purchasing.Supplier"
ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"

MAKE_RECEIPT = "/api/v1/purchasing/orders/{id}/make-receipt"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_masters(app: Any, tag: str = "ACME") -> dict[str, dict[str, Any]]:
    supplier = await _create(app, SUPPLIER, {"supplier_name": f"{tag} Supply"})
    item = await _create(app, ITEM, {"item_code": f"{tag}-W", "item_name": f"{tag} widget"})
    warehouse = await _create(app, WAREHOUSE, {"warehouse_name": f"{tag} Main"})
    return {"supplier": supplier, "item": item, "warehouse": warehouse}


async def _seed_order(
    app: Any,
    masters: dict[str, dict[str, Any]],
    lines: list[dict[str, Any]] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "supplier": masters["supplier"]["id"],
        "order_date": "2026-03-01",
        "lines": lines
        if lines is not None
        else [
            {
                "item": masters["item"]["id"],
                "qty": "10",
                "rate": "100",
                "tax_rate": "10",
            }
        ],
    }
    values.update(overrides)
    return await _create(app, ORDER, values)


async def _transition(
    app: Any, entity: str, document_id: str, action: str, version: int, **extra: Any
) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{document_id}/actions/{action}",
        json={"version": version, **extra},
    )


async def _approve(app: Any, order: dict[str, Any]) -> dict[str, Any]:
    """Submit for approval and approve (small orders: Purchase Manager)."""
    pending = await _transition(app, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await _transition(app, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text
    return approved.json()


async def _bin_qty(tenant_id: UUID, warehouse_id: str, item_id: str) -> Decimal:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        total = await admin.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
            " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3 AND deleted_at IS NULL",
            tenant_id,
            UUID(warehouse_id),
            UUID(item_id),
        )
        return Decimal(str(total))
    finally:
        await admin.close()


async def test_po_approval_receipt_end_to_end(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    tenant_id = purchasing_tenants["tenant_id"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager)

    order = await _seed_order(buyer, masters)
    assert order["name"].startswith("PUR-ORD-")
    assert order["subtotal"] == "1000.00"
    assert order["tax_total"] == "100.00"
    assert order["grand_total"] == "1100.00"
    assert order["approval_cents"] == 110000
    assert order["lines"][0]["amount"] == "1000.00"
    assert order["workflow_state"] == "Draft"
    assert order["status"] == "Draft"

    order = await _approve(manager, order)
    assert order["workflow_state"] == "Approved"
    assert order["docstatus"] == 1
    assert order["status"] == "To Receive"

    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"], "posting_date": "2026-03-05"},
    )
    assert made.status_code == 201, made.text
    receipt_id = made.json()["receipt"]["id"]
    assert made.json()["receipt"]["name"].startswith("PUR-RCT-")

    submitted = await _transition(manager, RECEIPT, receipt_id, "submit", 1)
    assert submitted.status_code == 200, submitted.text
    receipt = submitted.json()
    assert receipt["stock_entry"] is not None

    assert await _bin_qty(tenant_id, masters["warehouse"]["id"], masters["item"]["id"]) == Decimal(
        10
    )
    reread = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "Completed"

    cancelled = await _transition(manager, RECEIPT, receipt_id, "cancel", receipt["version"])
    assert cancelled.status_code == 200, cancelled.text
    assert await _bin_qty(tenant_id, masters["warehouse"]["id"], masters["item"]["id"]) == Decimal(
        0
    )
    reread = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "To Receive"


async def test_client_totals_are_overwritten(purchasing_tenants: dict[str, Any]) -> None:
    manager = app_for(
        purchasing_tenants["users"]["manager"],
        ("Purchase Manager", "Purchase User", "Stock Manager"),
    )
    masters = await _seed_masters(manager)
    order = await _seed_order(
        manager,
        masters,
        lines=[{"item": masters["item"]["id"], "qty": "2", "rate": "5", "amount": "1.00"}],
        subtotal="1.00",
        tax_total="1.00",
        grand_total="1.00",
    )
    assert order["subtotal"] == "10.00"
    assert order["tax_total"] == "0.00"
    assert order["grand_total"] == "10.00"
    assert order["lines"][0]["amount"] == "10.00"

    # NOTE: the PATCH resends the order date: the generic PATCH writes
    # back stored date strings for omitted date fields, which the
    # database refuses (platform bug, filed as an open question).
    patched = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": order["version"], "order_date": "2026-03-01", "grand_total": "777.00"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["grand_total"] == "10.00"


async def test_totals_round_half_up(purchasing_tenants: dict[str, Any]) -> None:
    manager = app_for(purchasing_tenants["users"]["manager"], ("Purchase Manager", "Stock Manager"))
    masters = await _seed_masters(manager, tag="ROUND")
    order = await _seed_order(
        manager,
        masters,
        lines=[{"item": masters["item"]["id"], "qty": "3", "rate": "19.995", "tax_rate": "7.5"}],
    )
    assert order["lines"][0]["amount"] == "59.99"
    assert order["subtotal"] == "59.99"
    assert order["tax_total"] == "4.50"
    assert order["grand_total"] == "64.49"
    assert order["approval_cents"] == 6449


async def test_big_order_needs_director(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    director = app_for(users["director"], ("Director",))
    masters = await _seed_masters(manager, tag="BIG")

    order = await _seed_order(
        buyer,
        masters,
        lines=[{"item": masters["item"]["id"], "qty": "100", "rate": "1200"}],
    )
    assert order["grand_total"] == "120000.00"
    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    version = pending.json()["version"]

    refused = await _transition(manager, ORDER, order["id"], "Approve", version)
    assert refused.status_code == 400, refused.text
    assert "condition" in refused.text

    wrong_chair = await _transition(director, ORDER, order["id"], "Approve", version)
    assert wrong_chair.status_code == 403, wrong_chair.text

    unknown = await _transition(director, ORDER, order["id"], "Approve (Board)", version)
    assert unknown.status_code == 404, unknown.text

    approved = await _transition(director, ORDER, order["id"], "Approve (Director)", version)
    assert approved.status_code == 200, approved.text
    assert approved.json()["workflow_state"] == "Approved"


async def test_small_order_rejects_director_approve(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    director = app_for(users["director"], ("Director",))
    masters = await _seed_masters(manager, tag="SMALL")

    order = await _seed_order(manager, masters)
    pending = await _transition(
        manager, ORDER, order["id"], "Submit for Approval", order["version"]
    )
    assert pending.status_code == 200, pending.text
    refused = await _transition(
        director, ORDER, order["id"], "Approve (Director)", pending.json()["version"]
    )
    assert refused.status_code == 400, refused.text
    assert "condition" in refused.text


async def test_reject_needs_comment_and_returns_to_draft(
    purchasing_tenants: dict[str, Any],
) -> None:
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="REJ")

    order = await _seed_order(buyer, masters)
    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    version = pending.json()["version"]

    silent = await _transition(manager, ORDER, order["id"], "Reject", version)
    assert silent.status_code == 400, silent.text
    assert "comment" in silent.text

    rejected = await _transition(
        manager, ORDER, order["id"], "Reject", version, comment="Too expensive"
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["workflow_state"] == "Rejected"

    # Rejected is terminal in the shipped workflow (no outgoing
    # transition): the order stays editable for the buyer but only a
    # new order (or a tenant workflow customization) moves it on.
    stuck = await _transition(
        buyer, ORDER, order["id"], "Submit for Approval", rejected.json()["version"]
    )
    assert stuck.status_code == 400, stuck.text

    reworked = await api_request(
        buyer,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={
            "version": rejected.json()["version"],
            "order_date": "2026-03-01",
            "required_by_date": "2026-04-01",
        },
    )
    assert reworked.status_code == 200, reworked.text


async def test_workflow_role_matrix(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    visitor = app_for(users["visitor"], ("Visitor",))
    masters = await _seed_masters(manager, tag="ROLE")

    order = await _seed_order(buyer, masters)

    manager_only = app_for(users["manager"], ("Purchase Manager", "Stock Manager"))
    no_role = await _transition(
        manager_only, ORDER, order["id"], "Submit for Approval", order["version"]
    )
    assert no_role.status_code == 403, no_role.text

    visitor_try = await _transition(visitor, ORDER, order["id"], "Submit for Approval", 1)
    assert visitor_try.status_code == 403, visitor_try.text

    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    version = pending.json()["version"]

    buyer_approve = await _transition(buyer, ORDER, order["id"], "Approve", version)
    assert buyer_approve.status_code == 403, buyer_approve.text


async def test_stale_version_conflicts(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="STALE")

    order = await _seed_order(buyer, masters)
    stale = await _transition(buyer, ORDER, order["id"], "Submit for Approval", 999)
    assert stale.status_code == 409, stale.text

    pending = await _transition(buyer, ORDER, order["id"], "Submit for Approval", order["version"])
    assert pending.status_code == 200, pending.text
    approved = await _transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text
    reread = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert reread.status_code == 201, reread.text


async def test_direct_workflow_state_write_refused(purchasing_tenants: dict[str, Any]) -> None:
    manager = app_for(purchasing_tenants["users"]["manager"], ("Purchase Manager", "Stock Manager"))
    masters = await _seed_masters(manager, tag="WS")

    refused = await api_request(
        manager,
        "POST",
        f"/api/v1/resource/{ORDER}",
        json={
            "supplier": masters["supplier"]["id"],
            "order_date": "2026-03-01",
            "workflow_state": "Approved",
            "lines": [{"item": masters["item"]["id"], "qty": "1", "rate": "1"}],
        },
    )
    assert refused.status_code == 400, refused.text

    order = await _seed_order(manager, masters)
    patched = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": order["version"], "workflow_state": "Approved"},
    )
    assert patched.status_code == 400, patched.text


async def test_status_direct_edit_refused(purchasing_tenants: dict[str, Any]) -> None:
    manager = app_for(
        purchasing_tenants["users"]["manager"],
        ("Purchase Manager", "Purchase User", "Stock Manager"),
    )
    masters = await _seed_masters(manager, tag="ST")
    order = await _seed_order(manager, masters)
    patched = await api_request(
        manager,
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": order["version"], "status": "Completed"},
    )
    assert patched.status_code == 400, patched.text


async def test_partial_receipt_then_completed(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    tenant_id = purchasing_tenants["tenant_id"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="PART")

    order = await _approve(manager, await _seed_order(manager, masters))
    line_id = order["lines"][0]["id"]

    first = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={
            "warehouse": masters["warehouse"]["id"],
            "lines": [{"purchase_order_line": line_id, "qty": "4"}],
        },
    )
    assert first.status_code == 201, first.text
    submitted = await _transition(manager, RECEIPT, first.json()["receipt"]["id"], "submit", 1)
    assert submitted.status_code == 200, submitted.text
    assert await _bin_qty(tenant_id, masters["warehouse"]["id"], masters["item"]["id"]) == Decimal(
        4
    )
    reread = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "To Receive"

    second = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert second.status_code == 201, second.text
    assert second.json()["receipt"]["id"] != first.json()["receipt"]["id"]
    submitted = await _transition(manager, RECEIPT, second.json()["receipt"]["id"], "submit", 1)
    assert submitted.status_code == 200, submitted.text
    assert await _bin_qty(tenant_id, masters["warehouse"]["id"], masters["item"]["id"]) == Decimal(
        10
    )
    reread = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "Completed"

    empty = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert empty.status_code == 409, empty.text


async def test_over_receipt_refused_at_make_and_submit(
    purchasing_tenants: dict[str, Any],
) -> None:
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="OVER")

    order = await _approve(manager, await _seed_order(manager, masters))
    line_id = order["lines"][0]["id"]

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
            "lines": [{"item": masters["item"]["id"], "qty": "99", "purchase_order_line": line_id}],
        },
    )
    submit = await _transition(manager, RECEIPT, receipt["id"], "submit", receipt["version"])
    assert submit.status_code == 400, submit.text


async def test_make_receipt_needs_approved_order(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="DRAFT")

    draft = await _seed_order(manager, masters)
    refused = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=draft["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert refused.status_code == 400, refused.text


async def test_make_receipt_cross_tenant_is_404(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    stranger = app_for(purchasing_tenants["other"], ("Tenant Admin",))
    masters = await _seed_masters(manager, tag="XEN")

    order = await _approve(manager, await _seed_order(manager, masters))
    response = await api_request(
        stranger,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert response.status_code == 404, response.text


async def test_make_receipt_write_grant_is_owner_aware(
    purchasing_tenants: dict[str, Any],
) -> None:
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="OWN")

    order = await _approve(manager, await _seed_order(buyer, masters))

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        from purchasing_helpers import add_user as _add_user

        other_buyer = await _add_user(
            admin, purchasing_tenants["tenant_id"], "otherbuyer", "Purchase User"
        )
    finally:
        await admin.close()
    stranger = app_for(other_buyer, ("Purchase User", "Stock User"))

    refused = await api_request(
        stranger,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert refused.status_code == 403, refused.text


async def test_receipt_submit_without_stock_grants_is_forbidden(
    purchasing_tenants: dict[str, Any],
) -> None:
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User",))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="NOSTOCK")

    order = await _approve(manager, await _seed_order(manager, masters))
    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert made.status_code == 201, made.text
    submit = await _transition(buyer, RECEIPT, made.json()["receipt"]["id"], "submit", 1)
    assert submit.status_code == 403, submit.text


async def test_cancel_receipt_with_consumed_stock_fails_cleanly(
    purchasing_tenants: dict[str, Any],
) -> None:
    users = purchasing_tenants["users"]
    tenant_id = purchasing_tenants["tenant_id"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="EAT")

    order = await _approve(manager, await _seed_order(manager, masters))
    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    receipt_id = made.json()["receipt"]["id"]
    submitted = await _transition(manager, RECEIPT, receipt_id, "submit", 1)
    assert submitted.status_code == 200, submitted.text
    version = submitted.json()["version"]

    issue = await _create(
        manager,
        "inventory.StockEntry",
        {
            "entry_type": "Issue",
            "posting_date": "2026-03-07",
            "lines": [
                {
                    "item": masters["item"]["id"],
                    "qty": "10",
                    "source_warehouse": masters["warehouse"]["id"],
                }
            ],
        },
    )
    issued = await _transition(
        manager, "inventory.StockEntry", issue["id"], "submit", issue["version"]
    )
    assert issued.status_code == 200, issued.text
    assert await _bin_qty(tenant_id, masters["warehouse"]["id"], masters["item"]["id"]) == Decimal(
        0
    )

    failed = await _transition(manager, RECEIPT, receipt_id, "cancel", version)
    assert failed.status_code in (400, 409, 422, 500), failed.text
    reread = await api_request(manager, "GET", f"/api/v1/resource/{RECEIPT}/{receipt_id}")
    assert reread.json()["docstatus"] == 1
    assert await _bin_qty(tenant_id, masters["warehouse"]["id"], masters["item"]["id"]) == Decimal(
        0
    )


async def test_cancelled_order_keeps_cancelled_on_receipt_cancel(
    purchasing_tenants: dict[str, Any],
) -> None:
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="CXO")

    order = await _approve(manager, await _seed_order(manager, masters))
    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    receipt_id = made.json()["receipt"]["id"]
    submitted = await _transition(manager, RECEIPT, receipt_id, "submit", 1)
    assert submitted.status_code == 200, submitted.text

    reread = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    cancelled = await _transition(manager, ORDER, order["id"], "Cancel", reread.json()["version"])
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "Cancelled"

    unreceived = await _transition(
        manager, RECEIPT, receipt_id, "cancel", submitted.json()["version"]
    )
    assert unreceived.status_code == 200, unreceived.text
    reread = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "Cancelled"


async def test_empty_order_cannot_approve(purchasing_tenants: dict[str, Any]) -> None:
    manager = app_for(
        purchasing_tenants["users"]["manager"],
        ("Purchase Manager", "Purchase User", "Stock Manager"),
    )
    masters = await _seed_masters(manager, tag="EMPTY")
    order = await _create(
        manager,
        ORDER,
        {"supplier": masters["supplier"]["id"], "order_date": "2026-03-01"},
    )
    pending = await _transition(
        manager, ORDER, order["id"], "Submit for Approval", order["version"]
    )
    assert pending.status_code == 200, pending.text
    refused = await _transition(manager, ORDER, order["id"], "Approve", pending.json()["version"])
    assert refused.status_code == 400, refused.text


async def test_completed_order_etag_moves_with_status(purchasing_tenants: dict[str, Any]) -> None:
    """A receipt completing the order must move its ETag (issue #274, round 5).

    The receipt submit updates the order status through the data layer; the
    kernel's version rule bumps the row, so a conditional GET with the old
    ``If-None-Match`` answers 200 with the new status and ETag — never a
    stale 304 — and the fresh ETag still 304s.
    """
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="ETAG")

    order = await _seed_order(buyer, masters)
    order = await _approve(manager, order)
    assert order["status"] == "To Receive"

    first = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert first.status_code == 200, first.text
    old_etag = first.headers["etag"]
    old_version = first.json()["version"]

    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"], "posting_date": "2026-03-05"},
    )
    assert made.status_code == 201, made.text
    submitted = await _transition(manager, RECEIPT, made.json()["receipt"]["id"], "submit", 1)
    assert submitted.status_code == 200, submitted.text

    stale = await api_request(
        manager,
        "GET",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        headers={"If-None-Match": old_etag},
    )
    assert stale.status_code == 200, stale.text
    assert stale.json()["status"] == "Completed", stale.text
    assert stale.json()["version"] == old_version + 1, stale.text
    assert stale.headers["etag"] != old_etag, stale.headers

    fresh = await api_request(
        manager,
        "GET",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        headers={"If-None-Match": stale.headers["etag"]},
    )
    assert fresh.status_code == 304, fresh.text


async def test_concurrent_approve_single_winner(purchasing_tenants: dict[str, Any]) -> None:
    """Six simultaneous Approves: exactly one 200, five 409s, hooks once.

    The row lock serializes the transitions and the locked version check
    rejects the losers: without it all six succeed and the hooks run six
    times (issue #274, round 6). Looped to prove it is not flaky.
    """
    users = purchasing_tenants["users"]
    buyer = app_for(users["buyer"], ("Purchase User", "Stock User"))
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="RACE")
    for _ in range(10):
        order = await _seed_order(buyer, masters)
        pending = await _transition(
            manager, ORDER, order["id"], "Submit for Approval", order["version"]
        )
        assert pending.status_code == 200, pending.text
        pending_version = pending.json()["version"]
        results = await asyncio.gather(
            *(
                _transition(manager, ORDER, order["id"], "Approve", pending_version)
                for _ in range(6)
            )
        )
        codes = sorted(response.status_code for response in results)
        assert codes == [200, 409, 409, 409, 409, 409], codes
        final = await api_request(manager, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
        assert final.json()["docstatus"] == 1, final.text
        assert final.json()["status"] == "To Receive", final.text
        # One hook bump plus one transition bump: every loser rolled back.
        assert final.json()["version"] == pending_version + 2, final.text
        for response in results:
            if response.status_code == 409:
                assert response.json()["details"]["current_version"] == final.json()["version"]


async def test_invoice_sources_service_reads_orders_receipts_and_links(
    purchasing_tenants: dict[str, Any],
) -> None:
    """``purchasing.invoice_sources`` (issue #348): what Invoicing reads instead of tables."""
    from erp_purchasing.invoice_sources import InvoiceSourcesService

    users = purchasing_tenants["users"]
    tenant_id = purchasing_tenants["tenant_id"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    masters = await _seed_masters(manager, tag="SRC")
    order = await _approve(manager, await _seed_order(manager, masters))
    order_line = UUID(order["lines"][0]["id"])
    made = await api_request(
        manager,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert made.status_code == 201, made.text
    receipt_id = UUID(made.json()["receipt"]["id"])

    service = InvoiceSourcesService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        headers = await service.headers(
            admin, tenant_id=tenant_id, level="order", ids=[order["id"]]
        )
        assert headers[UUID(order["id"])].docstatus == 1
        receipts = await service.headers(
            admin, tenant_id=tenant_id, level="document", ids=[receipt_id]
        )
        assert receipts[receipt_id].order == UUID(order["id"])
        assert receipts[receipt_id].currency_code is None

        lines = await service.lines(admin, tenant_id=tenant_id, level="order", ids=[order_line])
        assert (lines[order_line].qty, lines[order_line].tax_rate) == (Decimal(10), Decimal(10))
        of_receipt = await service.lines_of(
            admin, tenant_id=tenant_id, level="document", parent_id=receipt_id
        )
        assert [line.order_line for line in of_receipt] == [order_line]
        assert await service.document_lines_for(
            admin, tenant_id=tenant_id, order_line_ids=[order_line]
        ) == {of_receipt[0].id: order_line}
        async with admin.transaction():
            await service.lock_lines(admin, tenant_id=tenant_id, level="order", ids=[order_line])
            await service.lock_lines(
                admin, tenant_id=tenant_id, level="document", ids=[of_receipt[0].id]
            )
        supplier = UUID(masters["supplier"]["id"])
        assert await service.party_names(admin, tenant_id=tenant_id, ids=[supplier]) == {
            supplier: "SRC Supply"
        }
        other_id = purchasing_tenants["other"]["tenant_id"]
        assert await service.party_names(admin, tenant_id=other_id, ids=[supplier]) == {}
        assert (
            await service.headers(admin, tenant_id=other_id, level="order", ids=[order["id"]]) == {}
        )
        assert (
            await service.lines_of(
                admin, tenant_id=other_id, level="document", parent_id=receipt_id
            )
            == []
        )
        assert (
            await service.document_lines_for(admin, tenant_id=other_id, order_line_ids=[order_line])
            == {}
        )
        locked: list[int] = []

        class _Recording:
            def __getattr__(self, name: str) -> Any:
                attribute = getattr(admin, name)
                if name != "fetch":
                    return attribute

                async def recorded(*args: Any, **kwargs: Any) -> Any:
                    result = await attribute(*args, **kwargs)
                    locked.append(len(result))
                    return result

                return recorded

        recording: Any = _Recording()
        async with admin.transaction():
            await service.lock_lines(recording, tenant_id=other_id, level="order", ids=[order_line])
            await service.lock_lines(
                recording, tenant_id=other_id, level="document", ids=[of_receipt[0].id]
            )
        assert locked == [0, 0]
    finally:
        await admin.close()


async def test_the_order_lock_does_not_wait_for_a_new_receipts_foreign_key(
    purchasing_tenants: dict[str, Any],
) -> None:
    """Submitting a receipt goes on while another one is being drafted for the order."""
    app = app_for(purchasing_tenants["users"]["admin"], ("Tenant Admin",))
    order = await _seed_order(app, await _seed_masters(app))
    order_id = UUID(order["id"])
    other, conn = await asyncpg.connect(ADMIN_DSN), await asyncpg.connect(ADMIN_DSN)
    try:
        async with other.transaction(), conn.transaction():
            await other.fetch(
                "SELECT 1 FROM purchasing.purchase_order WHERE id = $1 FOR KEY SHARE", order_id
            )
            await conn.execute("SET LOCAL lock_timeout = '2s'")
            await lock_order(conn, tenant_id=purchasing_tenants["tenant_id"], order_id=order_id)
    finally:
        await other.close()
        await conn.close()
