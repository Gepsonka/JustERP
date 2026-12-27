"""Simultaneous ``make-delivery`` requests ship an order once (issue #456)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import hold_rows
from sales_helpers import ADMIN_DSN, api_request, app_for
from test_sales_delivery import (
    DELIVERY,
    MAKE_DELIVERY,
    _cancel,
    _create,
    _order_for,
    _receipt,
    _seed_customer,
    _seed_item,
    _seed_warehouse,
    _submit,
)

pytestmark = pytest.mark.db

HOLD_LINES = "SELECT id FROM sales.sales_order_line WHERE id = ANY($1) FOR UPDATE"


async def _order(app: Any, qty: str = "10") -> tuple[dict[str, Any], str]:
    """A submitted order for ``qty`` pieces, and a warehouse that has plenty."""
    customer, item = await _seed_customer(app), await _seed_item(app, "SIM-W")
    warehouse = await _seed_warehouse(app, "SIM Main")
    await _receipt(app, item["id"], warehouse["id"], "100")
    return await _order_for(app, customer["id"], item["id"], qty), warehouse["id"]


async def _deliver(app: Any, order: dict[str, Any], warehouse: str, qty: str | None = None) -> Any:
    lines = [{"sales_order_line": order["lines"][0]["id"], "qty": qty}]
    return await api_request(
        app,
        "POST",
        MAKE_DELIVERY.format(id=order["id"]),
        json={"warehouse": warehouse, **({"lines": lines} if qty is not None else {})},
    )


async def test_simultaneous_requests_make_one_delivery(sales_tenants: dict[str, Any]) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)

    async with hold_rows(ADMIN_DSN, HOLD_LINES, [UUID(order["lines"][0]["id"])]) as queue:
        sent = asyncio.gather(*(_deliver(app, order, warehouse) for _ in range(16)))
        await queue.waiting(2)
    responses = await asyncio.wait_for(sent, timeout=60)

    made = [response for response in responses if response.status_code == 201]
    refused = [response for response in responses if response.status_code == 409]
    assert (len(made), len(refused)) == (1, 15), [response.text for response in responses]
    note = made[0].json()
    assert all(f"Taken up by drafts: {note['name']}." in r.json()["detail"] for r in refused)
    submitted = await _submit(app, DELIVERY, note["id"], note["version"])
    assert submitted.status_code == 200, submitted.text


async def test_the_refusal_names_the_drafts_in_the_way(sales_tenants: dict[str, Any]) -> None:
    """Asking for too much, and submitting a note that no longer fits."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    draft = (await _deliver(app, order, warehouse, "7")).json()

    refused = await _deliver(app, order, warehouse, "4")
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == (
        "The quantity over-delivers the sales order line: only 3 left to deliver."
        f" Taken up by drafts: {draft['name']}."
    )

    typed = await _create(
        app,
        DELIVERY,
        {
            "customer": order["customer"],
            "sales_order": order["id"],
            "posting_date": "2026-04-02",
            "warehouse": warehouse,
            "lines": [
                {
                    "item": order["lines"][0]["item"],
                    "qty": "10",
                    "rate": "10",
                    "sales_order_line": order["lines"][0]["id"],
                }
            ],
        },
    )
    too_much = await _submit(app, DELIVERY, typed["id"], typed["version"])
    assert too_much.status_code == 400, too_much.text
    assert "only 3 left" in too_much.json()["detail"]
    assert f"Taken up by drafts: {draft['name']}." in too_much.json()["detail"]
    # The note names what is in its way, not itself.
    assert typed["name"] not in too_much.json()["detail"]


async def test_delivering_next_to_submit_cancel_and_amend(sales_tenants: dict[str, Any]) -> None:
    """Every action on the delivery notes of one order at once: all go through."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    draft, submitted, cancelled = [
        (await _deliver(app, order, warehouse, "1")).json() for _ in range(3)
    ]
    submitted = (await _submit(app, DELIVERY, submitted["id"], submitted["version"])).json()
    cancelled = (await _submit(app, DELIVERY, cancelled["id"], cancelled["version"])).json()
    cancelled = (await _cancel(app, DELIVERY, cancelled["id"], cancelled["version"])).json()

    async with hold_rows(ADMIN_DSN, HOLD_LINES, [UUID(order["lines"][0]["id"])]) as queue:
        sent = asyncio.gather(
            _deliver(app, order, warehouse, "1"),
            _deliver(app, order, warehouse, "1"),
            _submit(app, DELIVERY, draft["id"], draft["version"]),
            _cancel(app, DELIVERY, submitted["id"], submitted["version"]),
            api_request(
                app,
                "POST",
                f"/api/v1/resource/{DELIVERY}/{cancelled['id']}/actions/amend",
                json={"version": cancelled["version"]},
            ),
        )
        # Submit and cancel take nothing from the order's lines.
        await queue.waiting(3)
    responses = await asyncio.wait_for(sent, timeout=60)

    assert [response.status_code for response in responses] == [201, 201, 200, 200, 200], [
        response.text for response in responses
    ]


async def test_an_order_cancelled_while_waiting_is_not_delivered(
    sales_tenants: dict[str, Any],
) -> None:
    """The request reads the order after its turn has come, not before."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)

    async with hold_rows(ADMIN_DSN, HOLD_LINES, [UUID(order["lines"][0]["id"])]) as queue:
        made = asyncio.create_task(_deliver(app, order, warehouse))
        await queue.waiting(1)
        cancelled = await _cancel(app, "sales.SalesOrder", order["id"], order["version"])
        assert cancelled.status_code == 200, cancelled.text

    response = await asyncio.wait_for(made, timeout=30)
    assert response.status_code == 400, response.text
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert not await admin.fetchval(
            "SELECT count(*) FROM sales.delivery_note WHERE sales_order = $1", UUID(order["id"])
        )
    finally:
        await admin.close()


async def test_only_the_drafts_of_that_line_are_named(sales_tenants: dict[str, Any]) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    items = [await _seed_item(app, code) for code in ("SIM-A", "SIM-B")]
    warehouse = (await _seed_warehouse(app, "SIM Two"))["id"]
    order = await _create(
        app,
        "sales.SalesOrder",
        {
            "customer": customer["id"],
            "order_date": "2026-04-01",
            "lines": [{"item": item["id"], "qty": "10", "rate": "10"} for item in items],
        },
    )
    order = (await _submit(app, "sales.SalesOrder", order["id"], order["version"])).json()

    async def deliver(line: int, qty: str) -> Any:
        return await api_request(
            app,
            "POST",
            MAKE_DELIVERY.format(id=order["id"]),
            json={
                "warehouse": warehouse,
                "lines": [{"sales_order_line": order["lines"][line]["id"], "qty": qty}],
            },
        )

    first, second = (await deliver(0, "7")).json(), (await deliver(1, "7")).json()

    refused = await deliver(0, "4")

    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"].endswith(f"Taken up by drafts: {first['name']}.")
    assert second["name"] not in refused.text


@pytest_asyncio.fixture
async def gap_free_notes(sales_tenants: dict[str, Any]) -> AsyncIterator[None]:
    """Delivery notes take their numbers from a gap-free series."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'naming_override', $3::jsonb)",
            sales_tenants["tenant_id"],
            DELIVERY,
            json.dumps({"series": "GF-.YYYY.-.#####", "gap_free": True}),
        )
        invalidate_all_cached()
        yield
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", sales_tenants["tenant_id"]
        )
        invalidate_all_cached()
        await admin.close()


def _typed(order: dict[str, Any], warehouse: str) -> dict[str, Any]:
    """A note for one piece of the order, as typed by hand."""
    line = order["lines"][0]
    return {
        "customer": order["customer"],
        "sales_order": order["id"],
        "posting_date": "2026-04-02",
        "warehouse": warehouse,
        "lines": [{"item": line["item"], "qty": "1", "rate": "10", "sales_order_line": line["id"]}],
    }


async def _in_turn(held: str, *requests: Any) -> list[Any]:
    """Queue ``requests`` one after the other behind the order line ``held``."""
    async with hold_rows(ADMIN_DSN, HOLD_LINES, [UUID(held)]) as queue:
        sent = []
        for waiting, request in enumerate(requests, start=1):
            sent.append(asyncio.create_task(request))
            await queue.waiting(waiting)
    responses = list(await asyncio.wait_for(asyncio.gather(*sent), timeout=30))
    assert [response.status_code for response in responses] == [201] * len(requests), [
        response.text for response in responses
    ]
    return responses


@pytest.mark.usefixtures("gap_free_notes")
async def test_gap_free_delivery_notes_do_not_deadlock(sales_tenants: dict[str, Any]) -> None:
    """``make-delivery`` queues for the line first, then a note typed by hand.

    If that one had its number by then, ``make-delivery`` would get the line
    and wait for the number.
    """
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)

    responses = await _in_turn(
        order["lines"][0]["id"],
        _deliver(app, order, warehouse, "1"),
        api_request(app, "POST", f"/api/v1/resource/{DELIVERY}", json=_typed(order, warehouse)),
    )

    assert sorted(response.json()["name"][-6:] for response in responses) == ["-00001", "-00002"]


@pytest.mark.usefixtures("gap_free_notes")
async def test_bulk_delivery_notes_do_not_deadlock(sales_tenants: dict[str, Any]) -> None:
    """The request locks the lines of all its notes before it takes a number (#502)."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    first, warehouse = await _order(app)
    second = await _order_for(app, first["customer"], first["lines"][0]["item"], "10")
    earlier, later = sorted((first, second), key=lambda order: UUID(order["lines"][0]["id"]))

    await _in_turn(
        later["lines"][0]["id"],
        _deliver(app, later, warehouse, "1"),
        api_request(
            app,
            "POST",
            f"/api/v1/resource/{DELIVERY}/bulk",
            json={
                "mode": "create",
                "items": [_typed(earlier, warehouse), _typed(later, warehouse)],
            },
        ),
    )
