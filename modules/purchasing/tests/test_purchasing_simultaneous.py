"""``make-receipt`` offers what neither receipts nor drafts hold (issue #456)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.testing import hold_rows
from purchasing_helpers import ADMIN_DSN, api_request, app_for
from test_purchasing_flow import (
    MAKE_RECEIPT,
    RECEIPT,
    _approve,
    _seed_masters,
    _seed_order,
    _transition,
)

pytestmark = pytest.mark.db

ROLES = ("Purchase Manager", "Purchase User", "Stock Manager")
HOLD_ORDER = "SELECT id FROM purchasing.purchase_order WHERE id = $1 FOR UPDATE"


async def _order(app: Any) -> tuple[dict[str, Any], str]:
    """An approved order for 10 pieces, and the warehouse to receive them in."""
    masters = await _seed_masters(app)
    return await _approve(app, await _seed_order(app, masters)), masters["warehouse"]["id"]


async def _receive(app: Any, order: dict[str, Any], warehouse: str, qty: str | None = None) -> Any:
    lines = [{"purchase_order_line": order["lines"][0]["id"], "qty": qty}]
    return await api_request(
        app,
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": warehouse, **({"lines": lines} if qty is not None else {})},
    )


async def _receipts(tenant_id: UUID) -> int:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        count: int = await admin.fetchval(
            "SELECT count(*) FROM purchasing.purchase_receipt WHERE tenant_id = $1", tenant_id
        )
        return count
    finally:
        await admin.close()


async def test_simultaneous_requests_make_one_receipt(purchasing_tenants: dict[str, Any]) -> None:
    app = app_for(purchasing_tenants["users"]["manager"], ROLES)
    order, warehouse = await _order(app)

    async with hold_rows(ADMIN_DSN, HOLD_ORDER, UUID(order["id"])) as queue:
        sent = asyncio.gather(*(_receive(app, order, warehouse) for _ in range(16)))
        await queue.waiting(2)
    responses = await asyncio.wait_for(sent, timeout=60)

    made = [response for response in responses if response.status_code == 201]
    refused = [response for response in responses if response.status_code == 409]
    assert (len(made), len(refused)) == (1, 15), [response.text for response in responses]
    assert await _receipts(purchasing_tenants["tenant_id"]) == 1
    name = made[0].json()["receipt"]["name"]
    assert all(f"Taken up by drafts: {name}." in r.json()["detail"] for r in refused)


async def test_a_draft_is_not_offered_again_but_stops_no_receipt(
    purchasing_tenants: dict[str, Any],
) -> None:
    """Drafts count for the proposal only: goods that arrived can be received."""
    app = app_for(purchasing_tenants["users"]["manager"], ROLES)
    order, warehouse = await _order(app)
    draft = await _receive(app, order, warehouse, "7")
    assert draft.status_code == 201, draft.text

    too_many = await _receive(app, order, warehouse, "4")
    assert too_many.status_code == 400, too_many.text
    assert too_many.json()["detail"] == (
        "The quantity is more than the purchase order line has left to receive: 3."
        f" Taken up by drafts: {draft.json()['receipt']['name']}."
    )
    rest = await _receive(app, order, warehouse)
    assert rest.status_code == 201, rest.text

    # A receipt typed by hand for all ten goes through next to both drafts.
    typed = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{RECEIPT}",
        json={
            "supplier": order["supplier"],
            "purchase_order": order["id"],
            "posting_date": "2026-03-06",
            "warehouse": warehouse,
            "lines": [
                {
                    "item": order["lines"][0]["item"],
                    "qty": "10",
                    "purchase_order_line": order["lines"][0]["id"],
                }
            ],
        },
    )
    assert typed.status_code == 201, typed.text
    submitted = await _transition(app, RECEIPT, typed.json()["id"], "submit", 1)
    assert submitted.status_code == 200, submitted.text


async def test_receiving_next_to_submit_cancel_and_amend(
    purchasing_tenants: dict[str, Any],
) -> None:
    """Every action on the receipts of one order at once: all go through."""
    app = app_for(purchasing_tenants["users"]["manager"], ROLES)
    order, warehouse = await _order(app)
    made = [(await _receive(app, order, warehouse, "1")).json()["receipt"] for _ in range(3)]
    draft, submitted, cancelled = made
    submitted = (await _transition(app, RECEIPT, submitted["id"], "submit", 1)).json()
    cancelled = (await _transition(app, RECEIPT, cancelled["id"], "submit", 1)).json()
    cancelled = (
        await _transition(app, RECEIPT, cancelled["id"], "cancel", cancelled["version"])
    ).json()

    async with hold_rows(ADMIN_DSN, HOLD_ORDER, UUID(order["id"])) as queue:
        sent = asyncio.gather(
            _receive(app, order, warehouse, "1"),
            _receive(app, order, warehouse, "1"),
            _transition(app, RECEIPT, draft["id"], "submit", 1),
            _transition(app, RECEIPT, submitted["id"], "cancel", submitted["version"]),
            _transition(app, RECEIPT, cancelled["id"], "amend", cancelled["version"]),
        )
        await queue.waiting(4)
    responses = await asyncio.wait_for(sent, timeout=60)

    assert [response.status_code for response in responses] == [201, 201, 200, 200, 200], [
        response.text for response in responses
    ]


async def _typed(app: Any, order: dict[str, Any], warehouse: str, qty: str, *links: str) -> None:
    """A draft receipt written by hand, ``qty`` for each link."""
    typed = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{RECEIPT}",
        json={
            "supplier": order["supplier"],
            "purchase_order": order["id"],
            "posting_date": "2026-03-06",
            "warehouse": warehouse,
            "lines": [
                {"item": order["lines"][0]["item"], "qty": qty, "purchase_order_line": link}
                for link in links
            ],
        },
    )
    assert typed.status_code == 201, typed.text


async def test_a_draft_with_a_broken_link_is_passed_over(
    purchasing_tenants: dict[str, Any],
) -> None:
    """The link is free text until the receipt is submitted."""
    app = app_for(purchasing_tenants["users"]["manager"], ROLES)
    order, warehouse = await _order(app)
    await _typed(app, order, warehouse, "3", "abc")
    line = order["lines"][0]["id"]
    await _typed(app, order, warehouse, "1", line, line.upper())

    made = await _receive(app, order, warehouse)

    assert made.status_code == 201, made.text
    receipt = await api_request(
        app, "GET", f"/api/v1/resource/{RECEIPT}/{made.json()['receipt']['id']}"
    )
    assert [Decimal(line["qty"]) for line in receipt.json()["lines"]] == [8]


async def test_the_rest_is_never_negative(purchasing_tenants: dict[str, Any]) -> None:
    app = app_for(purchasing_tenants["users"]["manager"], ROLES)
    order, warehouse = await _order(app)
    await _typed(app, order, warehouse, "15", order["lines"][0]["id"])

    refused = await _receive(app, order, warehouse, "1")

    assert refused.status_code == 400, refused.text
    assert "left to receive: 0." in refused.json()["detail"]


async def test_an_order_cancelled_while_waiting_is_not_received(
    purchasing_tenants: dict[str, Any],
) -> None:
    """The request reads the order again after its turn has come.

    The cancel queues first, so the order is cancelled when the request that
    found it approved gets the lock.
    """
    app = app_for(purchasing_tenants["users"]["manager"], ROLES)
    order, warehouse = await _order(app)

    async with hold_rows(ADMIN_DSN, HOLD_ORDER, UUID(order["id"])) as queue:
        cancelled = asyncio.create_task(
            _transition(app, "purchasing.PurchaseOrder", order["id"], "Cancel", order["version"])
        )
        await queue.waiting(1)
        made = asyncio.create_task(_receive(app, order, warehouse))
        await queue.waiting(2)

    assert (await asyncio.wait_for(cancelled, timeout=30)).status_code == 200
    response = await asyncio.wait_for(made, timeout=30)
    assert response.status_code == 400, response.text
    assert await _receipts(purchasing_tenants["tenant_id"]) == 0
