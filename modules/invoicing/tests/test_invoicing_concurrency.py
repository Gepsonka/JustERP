"""Invoicing concurrency: source-line locks and optimistic locking (issue #60).

Two invoices that together fit a source line can be submitted at the
same time: the submit path locks the source line rows, so each sees the
other's quantity and neither over-bills. A third invoice for the closed
remainder is refused afterwards. Submitting the same draft twice with
the same version is an optimistic-lock race: exactly one request wins,
the other answers 409.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_invoicing.service import InvoiceService
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    create_doc,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
ORDER = "sales.SalesOrder"
CUSTOMER = "crm.Customer"
ITEM = "inventory.Item"


async def _order(app: Any, *, qty: str = "10") -> dict[str, Any]:
    customer = await create_doc(app, CUSTOMER, {"customer_name": "Race Co"})
    item = await create_doc(app, ITEM, {"item_code": "RACE-W", "item_name": "Race widget"})
    order = await create_doc(
        app,
        ORDER,
        {
            "customer": customer["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": qty, "rate": "50"}],
        },
    )
    submitted = await submit_doc(app, ORDER, order)
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def _draft(app: Any, order: dict[str, Any], qty: str) -> dict[str, Any]:
    return await create_doc(
        app,
        INVOICE,
        {
            "customer": "Race Co",
            "posting_date": "2026-02-10",
            "sales_order": order["id"],
            "lines": [
                {
                    "item": "Race widget",
                    "item_id": order["lines"][0]["item"],
                    "qty": qty,
                    "rate": "50",
                    "sales_order_line": order["lines"][0]["id"],
                }
            ],
        },
    )


async def test_concurrent_partial_submits_fit_the_source_line(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _order(app, qty="10")
    first = await _draft(app, order, "5")
    second = await _draft(app, order, "5")

    responses = await asyncio.wait_for(
        asyncio.gather(
            submit_doc(app, INVOICE, first),
            submit_doc(app, INVOICE, second),
        ),
        timeout=30,
    )
    assert sorted(response.status_code for response in responses) == [200, 200], [
        response.text for response in responses
    ]

    admin = await connect_admin()
    try:
        billed = await admin.fetchval(
            "SELECT COALESCE(SUM(il.qty), 0)"
            " FROM invoicing.sales_invoice_line il"
            " JOIN invoicing.sales_invoice i"
            "   ON i.id = il.parent_id AND i.tenant_id = il.tenant_id"
            " WHERE il.tenant_id = $1 AND i.docstatus = 1",
            sales_tenant["tenant_id"],
        )
        assert Decimal(str(billed)) == Decimal(10)
        for invoice in (first, second):
            rows = await admin.fetch(
                "SELECT debit, credit FROM accounting.gl_entry"
                " WHERE tenant_id = $1 AND source_id = $2",
                sales_tenant["tenant_id"],
                UUID(invoice["id"]),
            )
            debit = sum((Decimal(str(row["debit"])) for row in rows), Decimal(0))
            credit = sum((Decimal(str(row["credit"])) for row in rows), Decimal(0))
            assert debit == credit == Decimal("250.00")

        third = await _draft(app, order, "1")
        refused = await submit_doc(app, INVOICE, third)
        assert refused.status_code == 400, refused.text
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
                sales_tenant["tenant_id"],
                UUID(third["id"]),
            )
            == 0
        )
    finally:
        await admin.close()


async def test_concurrent_submit_of_one_draft_conflicts_once(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await create_doc(
        app,
        INVOICE,
        {
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "lines": [{"item": "Widget", "qty": "1", "rate": "10"}],
        },
    )

    async def _submit() -> Any:
        return await api_request(
            app,
            "POST",
            f"/api/v1/resource/{INVOICE}/{invoice['id']}/actions/submit",
            json={"version": invoice["version"]},
        )

    responses = await asyncio.wait_for(
        asyncio.gather(_submit(), _submit()),
        timeout=30,
    )
    assert sorted(response.status_code for response in responses) == [200, 409], [
        response.text for response in responses
    ]
    admin = await connect_admin()
    try:
        originals = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_id = $2 AND is_reversal = false",
            tenants["tenant_id"],
            UUID(invoice["id"]),
        )
        assert originals == 2
    finally:
        await admin.close()


async def test_submit_waits_for_the_source_line_lock(
    sales_tenant: dict[str, Any],
) -> None:
    """The submit path locks the source order line before checking the cap.

    An admin transaction holds ``SELECT ... FOR UPDATE`` on the line; the
    submit must still be pending when a bounded wait expires, then finish
    once the lock is released. Removing ``_lock_rows`` makes the submit
    finish early and fails this test, so the lock is directly observable
    (the two-friendly-partials test cannot see it: both win either way).
    """
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _order(app, qty="10")
    draft = await _draft(app, order, "5")
    line_id = UUID(order["lines"][0]["id"])

    admin = await connect_admin()
    transaction = admin.transaction()
    await transaction.start()
    try:
        await admin.fetchrow(
            "SELECT id FROM sales.sales_order_line WHERE id = $1 FOR UPDATE", line_id
        )
        task = asyncio.create_task(submit_doc(app, INVOICE, draft))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.75)
        assert not task.done(), "submit must wait for the held source-line lock"
    finally:
        await transaction.rollback()
        await admin.close()
    response = await asyncio.wait_for(task, timeout=15)
    assert response.status_code == 200, response.text


async def test_the_invoice_lock_does_not_wait_for_a_foreign_key_check(
    sales_tenant: dict[str, Any],
) -> None:
    """Deleting an account checks the invoices that name it with ``KEY SHARE``.

    The payment that locks such an invoice then posts to accounts, so it must
    not wait here for the delete.
    """
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    invoice = await _draft(app, await _order(app, qty="1"), "1")
    other, conn = await connect_admin(), await connect_admin()
    try:
        async with other.transaction(), conn.transaction():
            await other.fetch(
                "SELECT 1 FROM invoicing.sales_invoice WHERE id = $1 FOR KEY SHARE", invoice["id"]
            )
            await conn.execute("SET LOCAL lock_timeout = '2s'")
            pair = (INVOICE, UUID(invoice["id"]))
            locked = await InvoiceService().lock_invoices(
                conn, tenant_id=sales_tenant["tenant_id"], invoices=[pair]
            )
            assert list(locked) == [pair]
    finally:
        await other.close()
        await conn.close()
