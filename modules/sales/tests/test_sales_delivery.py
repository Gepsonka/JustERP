"""Sales delivery tests (issue #48).

Partial deliveries, over-delivery refusal (at ``make-delivery`` and at
submit), the submitted-order gate, shortage refusals that post nothing,
order completion and reopening, and the cancel guard for orders with
live delivery notes — all through the real API with ledger assertions.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from sales_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

QUOTATION = "sales.Quotation"
ORDER = "sales.SalesOrder"
DELIVERY = "sales.DeliveryNote"
PRICE = "sales.ItemPrice"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"
WAREHOUSE = "inventory.Warehouse"
ENTRY = "inventory.StockEntry"

MAKE_DELIVERY = "/api/v1/sales/orders/{id}/make-delivery"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _submit(app: Any, entity: str, doc_id: str, version: int = 1) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}/{doc_id}/actions/submit", json={"version": version}
    )


async def _cancel(app: Any, entity: str, doc_id: str, version: int) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/resource/{entity}/{doc_id}/actions/cancel", json={"version": version}
    )


async def _seed_customer(app: Any) -> dict[str, Any]:
    return await _create(app, CUSTOMER, {"customer_name": "Delivery Co", "status": "Active"})


async def _seed_item(app: Any, code: str) -> dict[str, Any]:
    return await _create(app, ITEM, {"item_code": code, "item_name": f"Item {code}"})


async def _seed_warehouse(app: Any, name: str) -> dict[str, Any]:
    return await _create(app, WAREHOUSE, {"warehouse_name": name})


async def _seed_price(app: Any, item_id: str, price: str = "10") -> dict[str, Any]:
    return await _create(app, PRICE, {"item": item_id, "currency_code": "USD", "price": price})


async def _receipt(app: Any, item_id: str, warehouse_id: str, qty: str) -> None:
    entry = await _create(
        app,
        ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": item_id, "qty": qty, "target_warehouse": warehouse_id}],
        },
    )
    submitted = await _submit(app, ENTRY, entry["id"])
    assert submitted.status_code == 200, submitted.text


async def _order_for(
    app: Any,
    customer_id: str,
    item_id: str,
    qty: str,
    *,
    rate: str = "10",
    submit: bool = True,
) -> dict[str, Any]:
    order = await _create(
        app,
        ORDER,
        {
            "customer": customer_id,
            "order_date": "2026-04-01",
            "lines": [{"item": item_id, "qty": qty, "rate": rate}],
        },
    )
    if submit:
        response = await _submit(app, ORDER, order["id"], version=order["version"])
        assert response.status_code == 200, response.text
        return response.json()
    return order


async def _bin_qty(tenant_id: UUID, warehouse_id: str, item_id: str) -> Decimal:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        total = await admin.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
            " WHERE tenant_id = $1 AND warehouse = $2 AND item = $3",
            tenant_id,
            UUID(warehouse_id),
            UUID(item_id),
        )
        return Decimal(str(total))
    finally:
        await admin.close()


async def _ledger_count(tenant_id: UUID, item_id: str) -> int:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        return await admin.fetchval(
            "SELECT COUNT(*) FROM inventory.stock_ledger_entry WHERE tenant_id = $1 AND item = $2",
            tenant_id,
            UUID(item_id),
        )
    finally:
        await admin.close()


async def test_partial_deliveries_complete_the_order(sales_tenants: dict[str, Any]) -> None:
    """Two partial shipments: the order stays To Deliver, then Completes."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-001")
    warehouse = await _seed_warehouse(app, "Part store")
    await _receipt(app, item["id"], warehouse["id"], "10")
    order = await _order_for(app, customer["id"], item["id"], "10")

    first = await api_request(
        app,
        "POST",
        MAKE_DELIVERY.format(id=order["id"]),
        json={
            "warehouse": warehouse["id"],
            "lines": [{"sales_order_line": order["lines"][0]["id"], "qty": "4"}],
        },
    )
    assert first.status_code == 201, first.text
    shipped = await _submit(app, DELIVERY, first.json()["id"], version=first.json()["version"])
    assert shipped.status_code == 200, shipped.text

    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "To Deliver"

    second = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert second.status_code == 201, second.text
    assert second.json()["lines"][0]["qty"] == "6"
    shipped_two = await _submit(
        app, DELIVERY, second.json()["id"], version=second.json()["version"]
    )
    assert shipped_two.status_code == 200, shipped_two.text

    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "Completed"


async def test_fully_delivered_order_is_a_409(sales_tenants: dict[str, Any]) -> None:
    """No undelivered quantity left: ``make-delivery`` is a 409, not an empty note."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-002")
    warehouse = await _seed_warehouse(app, "Part store 2")
    await _receipt(app, item["id"], warehouse["id"], "5")
    order = await _order_for(app, customer["id"], item["id"], "5")

    first = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert first.status_code == 201, first.text
    assert (
        await _submit(app, DELIVERY, first.json()["id"], version=first.json()["version"])
    ).status_code == 200

    second = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )

    assert second.status_code == 409
    assert second.json()["details"]["sales_order"]["id"] == order["id"]


async def test_over_delivery_refused_at_make(sales_tenants: dict[str, Any]) -> None:
    """Requesting more than the undelivered rest is a 400 with the remainder."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-003")
    warehouse = await _seed_warehouse(app, "Part store 3")
    await _receipt(app, item["id"], warehouse["id"], "10")
    order = await _order_for(app, customer["id"], item["id"], "10")

    response = await api_request(
        app,
        "POST",
        MAKE_DELIVERY.format(id=order["id"]),
        json={
            "warehouse": warehouse["id"],
            "lines": [{"sales_order_line": order["lines"][0]["id"], "qty": "11"}],
        },
    )

    assert response.status_code == 400
    assert "10" in response.json()["errors"][0]["message"]


async def test_over_delivery_refused_at_submit(sales_tenants: dict[str, Any]) -> None:
    """A hand-written note over the order line is refused on submit."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-004")
    warehouse = await _seed_warehouse(app, "Part store 4")
    await _receipt(app, item["id"], warehouse["id"], "20")
    order = await _order_for(app, customer["id"], item["id"], "10")

    note = await _create(
        app,
        DELIVERY,
        {
            "customer": customer["id"],
            "sales_order": order["id"],
            "posting_date": "2026-04-02",
            "warehouse": warehouse["id"],
            "lines": [
                {
                    "item": item["id"],
                    "qty": "11",
                    "rate": "10",
                    "sales_order_line": order["lines"][0]["id"],
                }
            ],
        },
    )

    response = await _submit(app, DELIVERY, note["id"], version=note["version"])

    assert response.status_code == 400
    assert "over-delivers" in response.text


async def test_delivery_needs_a_submitted_order(sales_tenants: dict[str, Any]) -> None:
    """Deliveries against draft orders are refused at submit and at make."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-005")
    warehouse = await _seed_warehouse(app, "Part store 5")
    order = await _order_for(app, customer["id"], item["id"], "2", submit=False)

    refused_make = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert refused_make.status_code == 400

    note = await _create(
        app,
        DELIVERY,
        {
            "customer": customer["id"],
            "sales_order": order["id"],
            "posting_date": "2026-04-02",
            "warehouse": warehouse["id"],
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    refused_submit = await _submit(app, DELIVERY, note["id"], version=note["version"])
    assert refused_submit.status_code == 400


async def test_shortage_refuses_and_posts_nothing(sales_tenants: dict[str, Any]) -> None:
    """Two on hand, five to ship: the submit fails and the ledger is untouched."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = sales_tenants["tenant_id"]
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-006")
    warehouse = await _seed_warehouse(app, "Part store 6")
    await _receipt(app, item["id"], warehouse["id"], "2")
    order = await _order_for(app, customer["id"], item["id"], "5")
    before = await _ledger_count(tenant_id, item["id"])

    made = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert made.status_code == 201, made.text
    note = made.json()

    response = await _submit(app, DELIVERY, note["id"], version=note["version"])

    assert response.status_code == 400
    # Nothing posted: no ledger rows, the bins are unchanged, the note is
    # still a draft and no stock entry draft is left behind either.
    assert await _ledger_count(tenant_id, item["id"]) == before
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal(2)
    reread = await api_request(app, "GET", f"/api/v1/resource/{DELIVERY}/{note['id']}")
    assert reread.json()["docstatus"] == 0
    assert reread.json()["stock_entry"] is None
    entries = await api_request(app, "GET", f"/api/v1/resource/{ENTRY}")
    issues = [row for row in entries.json()["items"] if row["entry_type"] == "Issue"]
    assert issues == []


async def test_cancel_reverses_stock_and_reopens_the_order(
    sales_tenants: dict[str, Any],
) -> None:
    """Cancelling the delivery appends reversals and the order delivers again."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = sales_tenants["tenant_id"]
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-007")
    warehouse = await _seed_warehouse(app, "Part store 7")
    await _receipt(app, item["id"], warehouse["id"], "8")
    order = await _order_for(app, customer["id"], item["id"], "8")

    made = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    shipped = await _submit(app, DELIVERY, made.json()["id"], version=made.json()["version"])
    assert shipped.status_code == 200, shipped.text
    assert (await _bin_qty(tenant_id, warehouse["id"], item["id"])) == Decimal(0)

    cancelled = await _cancel(app, DELIVERY, made.json()["id"], version=shipped.json()["version"])

    assert cancelled.status_code == 200, cancelled.text
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal(8)
    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "To Deliver"


async def test_order_cancel_refused_with_live_notes(sales_tenants: dict[str, Any]) -> None:
    """An order with a delivery draft cannot cancel; without notes it can."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-008")
    warehouse = await _seed_warehouse(app, "Part store 8")
    order = await _order_for(app, customer["id"], item["id"], "3")

    made = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert made.status_code == 201, made.text
    live = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")

    refused = await _cancel(app, ORDER, order["id"], version=live.json()["version"])

    assert refused.status_code == 400

    note_id = made.json()["id"]
    draft = await api_request(app, "GET", f"/api/v1/resource/{DELIVERY}/{note_id}")
    deleted = await api_request(
        app,
        "DELETE",
        f"/api/v1/resource/{DELIVERY}/{note_id}",
        json={"version": draft.json()["version"]},
    )
    assert deleted.status_code in (200, 204), deleted.text
    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    cancelled = await _cancel(app, ORDER, order["id"], version=reread.json()["version"])

    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "Cancelled"


async def test_manual_unlinked_lines_skip_the_order_guard(
    sales_tenants: dict[str, Any],
) -> None:
    """Lines without an order link still move stock but never complete the order."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = sales_tenants["tenant_id"]
    customer = await _seed_customer(app)
    item = await _seed_item(app, "PART-009")
    warehouse = await _seed_warehouse(app, "Part store 9")
    await _receipt(app, item["id"], warehouse["id"], "50")
    order = await _order_for(app, customer["id"], item["id"], "10")

    note = await _create(
        app,
        DELIVERY,
        {
            "customer": customer["id"],
            "sales_order": order["id"],
            "posting_date": "2026-04-02",
            "warehouse": warehouse["id"],
            "lines": [{"item": item["id"], "qty": "20", "rate": "10"}],
        },
    )
    shipped = await _submit(app, DELIVERY, note["id"], version=note["version"])

    assert shipped.status_code == 200, shipped.text
    assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == Decimal(30)
    reread = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert reread.json()["status"] == "To Deliver"


async def test_completed_order_etag_moves_with_status(sales_tenants: dict[str, Any]) -> None:
    """A delivery completing the order must move its ETag (issue #274, round 5).

    Same contract as the purchasing receipt flow: the delivery submit moves
    the order status through the data layer, the kernel's version rule
    bumps the row, and a conditional GET with the old ``If-None-Match`` answers 200
    with the new status and ETag instead of a stale 304.
    """
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "ETAG-001")
    warehouse = await _seed_warehouse(app, "ETag store")
    await _receipt(app, item["id"], warehouse["id"], "10")
    order = await _order_for(app, customer["id"], item["id"], "10")
    assert order["status"] == "To Deliver"

    first = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert first.status_code == 200, first.text
    old_etag = first.headers["etag"]
    old_version = first.json()["version"]

    made = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert made.status_code == 201, made.text
    shipped = await _submit(app, DELIVERY, made.json()["id"], version=made.json()["version"])
    assert shipped.status_code == 200, shipped.text

    stale = await api_request(
        app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}", headers={"If-None-Match": old_etag}
    )
    assert stale.status_code == 200, stale.text
    assert stale.json()["status"] == "Completed", stale.text
    assert stale.json()["version"] == old_version + 1, stale.text
    assert stale.headers["etag"] != old_etag, stale.headers

    fresh = await api_request(
        app,
        "GET",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        headers={"If-None-Match": stale.headers["etag"]},
    )
    assert fresh.status_code == 304, fresh.text


async def test_invoice_sources_service_reads_orders_notes_and_links(
    sales_tenants: dict[str, Any],
) -> None:
    """``sales.invoice_sources`` (issue #348): what Invoicing reads instead of sales tables."""
    from erp_core.services import ServiceRegistry, get_service_registry, set_service_registry
    from erp_crm.service import CUSTOMERS_SERVICE, CustomersService
    from erp_sales.invoice_sources import InvoiceSourcesService

    tenant_id = sales_tenants["tenant_id"]
    customer, order, note = await _source_documents(sales_tenants)
    order_line = UUID(order["lines"][0]["id"])
    note_line = UUID(note["lines"][0]["id"])

    service = InvoiceSourcesService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        headers = await service.headers(
            admin, tenant_id=tenant_id, level="order", ids=[order["id"], UUID(int=1)]
        )
        assert list(headers) == [UUID(order["id"])]
        assert headers[UUID(order["id"])].docstatus == 1
        notes = await service.headers(
            admin, tenant_id=tenant_id, level="document", ids=[note["id"]]
        )
        assert notes[UUID(note["id"])].order == UUID(order["id"])
        assert notes[UUID(note["id"])].docstatus == 0

        lines = await service.lines(admin, tenant_id=tenant_id, level="order", ids=[order_line])
        assert (lines[order_line].qty, lines[order_line].rate) == (Decimal(5), Decimal(7))
        assert lines[order_line].order_line is None
        of_note = await service.lines_of(
            admin, tenant_id=tenant_id, level="document", parent_id=UUID(note["id"])
        )
        assert [(line.id, line.order_line) for line in of_note] == [(note_line, order_line)]
        assert await service.document_lines_for(
            admin, tenant_id=tenant_id, order_line_ids=[order_line]
        ) == {note_line: order_line}
        async with admin.transaction():
            await service.lock_lines(admin, tenant_id=tenant_id, level="order", ids=[order_line])
            await service.lock_lines(admin, tenant_id=tenant_id, level="document", ids=[note_line])

        # Customer names come from CRM's service, not CRM's table.
        registry = ServiceRegistry()
        registry.provide(CUSTOMERS_SERVICE, CustomersService(), module="crm")
        registry.freeze()
        previous = get_service_registry()
        set_service_registry(registry)
        try:
            names = await service.party_names(admin, tenant_id=tenant_id, ids=[customer["id"]])
        finally:
            set_service_registry(previous)
        assert names == {UUID(customer["id"]): customer["customer_name"]}
    finally:
        await admin.close()


async def _source_documents(
    sales_tenants: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """A customer, a submitted order and its draft delivery note."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "SRC-001")
    warehouse = await _seed_warehouse(app, "Source store")
    await _receipt(app, item["id"], warehouse["id"], "10")
    order = await _order_for(app, customer["id"], item["id"], "5", rate="7")
    made = await api_request(
        app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
    )
    assert made.status_code == 201, made.text
    return customer, order, made.json()


async def test_invoice_sources_stay_in_their_tenant_and_batch(
    sales_tenants: dict[str, Any],
) -> None:
    """A real second tenant reads and locks nothing of tenant A; links cost one query."""
    from erp_sales.invoice_sources import InvoiceSourcesService

    tenant_id = sales_tenants["tenant_id"]
    _customer, order, note = await _source_documents(sales_tenants)
    order_line = UUID(order["lines"][0]["id"])
    note_line = UUID(note["lines"][0]["id"])
    service = InvoiceSourcesService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # The real second tenant sees nothing and locks nothing.
        other_id = sales_tenants["other"]["tenant_id"]
        assert await service.lines(admin, tenant_id=other_id, level="order", ids=[order_line]) == {}
        assert (
            await service.headers(admin, tenant_id=other_id, level="order", ids=[order["id"]]) == {}
        )
        assert (
            await service.lines_of(
                admin, tenant_id=other_id, level="document", parent_id=UUID(note["id"])
            )
            == []
        )
        assert (
            await service.document_lines_for(admin, tenant_id=other_id, order_line_ids=[order_line])
            == {}
        )
        recording = _Recording(admin)
        connection: Any = recording
        async with admin.transaction():
            await service.lock_lines(
                connection, tenant_id=other_id, level="order", ids=[order_line]
            )
            await service.lock_lines(
                connection, tenant_id=other_id, level="document", ids=[note_line]
            )
        assert recording.rows == [0, 0]
        # Many order lines: one query for every delivery link.
        recording = _Recording(admin)
        connection = recording
        await service.document_lines_for(
            connection, tenant_id=tenant_id, order_line_ids=[order_line, UUID(int=3), UUID(int=4)]
        )
        assert len(recording.rows) == 1
    finally:
        await admin.close()


class _Recording:
    """Record how many rows each query a service sends returns."""

    def __init__(self, connection: asyncpg.Connection) -> None:
        self.connection = connection
        self.rows: list[int] = []

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self.connection, name)
        if name != "fetch":
            return attribute

        async def recorded(*args: Any, **kwargs: Any) -> Any:
            result = await attribute(*args, **kwargs)
            self.rows.append(len(result))
            return result

        return recorded


async def test_deliveries_post_stock_under_a_stock_entry_workflow(
    sales_tenants: dict[str, Any],
) -> None:
    """The note's own entry is the system's to submit and cancel, on record (issue #410)."""
    tenant_id = sales_tenants["tenant_id"]
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app)
    item = await _seed_item(app, "FLOW-001")
    warehouse = await _seed_warehouse(app, "Flow store")
    await _receipt(app, item["id"], warehouse["id"], "5")
    order = await _order_for(app, customer["id"], item["id"], "5")
    workflow = {
        "workflow": "Stock approval",
        "states": [
            {"name": "New", "docstatus": 0},
            {"name": "Posted", "docstatus": 1},
            {"name": "Reversed", "docstatus": 2},
        ],
        "transitions": [
            {"name": "Post", "from": "New", "to": "Posted", "roles": ["Boss"]},
            {"name": "Reverse", "from": "Posted", "to": "Reversed", "roles": ["Boss"]},
        ],
    }
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'workflow', $3::jsonb)",
            tenant_id,
            ENTRY,
            json.dumps(workflow),
        )
        note = await api_request(
            app, "POST", MAKE_DELIVERY.format(id=order["id"]), json={"warehouse": warehouse["id"]}
        )
        shipped = await _submit(app, DELIVERY, note.json()["id"], version=note.json()["version"])
        assert shipped.status_code == 200, shipped.text
        assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == 0
        cancelled = await _cancel(app, DELIVERY, shipped.json()["id"], shipped.json()["version"])
        assert cancelled.status_code == 200, cancelled.text
        assert await _bin_qty(tenant_id, warehouse["id"], item["id"]) == 5
        rows = await admin.fetch(
            "SELECT diff->>'reason' AS reason FROM audit.change_log WHERE tenant_id = $1"
            " AND action = 'workflow_skip' ORDER BY created_at",
            tenant_id,
        )
        assert [row["reason"] for row in rows] == [
            "stock entry posted by a submitted delivery note",
            "stock entry reversed by a cancelled delivery note",
        ]
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await admin.close()
