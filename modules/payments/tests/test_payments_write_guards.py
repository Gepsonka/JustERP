"""Payments table guards as write hooks (issue #359).

The allocation guard and the matched statement line lock used to be
database triggers; they are payments-owned after-write hooks now. Every
test writes through the write layer (``erp_core.sdk``), the path every
engine and module write takes, and fails when the hook is unregistered.
Refusals keep the trigger's ``[user-facing]`` sentence, rendered by the
API as a 400 on ``body`` naming the entity.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core import errors
from erp_core.sdk import delete, insert, update
from erp_core.testing import create_app
from payments_helpers import (
    ALLOCATION_ROWS,
    STATEMENT_LINE_ROWS,
    allocation,
    api_request,
    app_for,
    connect_admin,
    create_payment,
    seed_invoice,
    submitted_invoice,
)
from starlette.requests import Request

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"


async def _rendered(exc: errors.ValidationError) -> tuple[int, dict[str, Any]]:
    """The API's problem response for ``exc`` (status and JSON body)."""
    handler = create_app().exception_handlers[errors.ValidationError]
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    response = await handler(request, exc)
    return response.status_code, json.loads(bytes(response.body))


def _allocation_row(
    payment_id: UUID, invoice: dict[str, Any], amount: str, owner: Any, *, idx: int = 1
) -> dict[str, Any]:
    return {
        "name": f"PAL-GUARD-{uuid.uuid4().hex[:8]}",
        "parent_id": payment_id,
        "parent_field": "allocations",
        "idx": idx,
        "invoice_type": "Sales Invoice",
        "invoice": UUID(str(invoice["id"])),
        "invoice_name": invoice.get("name", "unknown"),
        "allocated_amount": Decimal(amount),
        "owner_id": owner,
    }


async def _refusal(write: Any) -> errors.ValidationError:
    with pytest.raises(errors.ValidationError) as caught:
        await write
    return caught.value


async def test_allocation_guard_refuses_with_the_trigger_messages(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    tenant_id = tenants["tenant_id"]
    owner = tenants["users"]["admin"]["user_id"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, SALES, amount="100")
    draft_invoice = await seed_invoice(app, SALES, amount="100")
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="200",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="50")],
    )
    euro_payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="100",
        currency="EUR",
        exchange_rate="1.1",
    )
    removed = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], amount="100", allocations=[]
    )
    payment_id, euro_id = UUID(payment["id"]), UUID(euro_payment["id"])
    removed_id = UUID(removed["id"])
    stored = await connect_admin()
    transaction = stored.transaction()
    await transaction.start()
    try:
        # A soft-deleted payment: the kernel's child check refuses a
        # missing parent before any hook runs, a deleted one is ours.
        await stored.execute(
            "UPDATE payments.payment_entry SET deleted_at = now() WHERE tenant_id = $1 AND id = $2",
            tenant_id,
            removed_id,
        )

        def new(parent: UUID, target: dict[str, Any], amount: str) -> Any:
            return insert(
                stored,
                ALLOCATION_ROWS,
                _allocation_row(parent, target, amount, owner, idx=7),
                tenant_id=tenant_id,
            )

        def resize(amount: str) -> Any:
            return update(
                stored,
                ALLOCATION_ROWS,
                payment["allocations"][0]["id"],
                {"allocated_amount": Decimal(amount)},
                tenant_id=tenant_id,
            )

        cases = [
            (new(removed_id, invoice, "10"), "names an unknown payment"),
            (resize("250"), "exceeds the payment amount"),
            (new(payment_id, {"id": uuid.uuid4()}, "10"), "names an unknown invoice"),
            (new(payment_id, draft_invoice, "10"), "names an invoice that is not submitted"),
            (new(euro_id, invoice, "10"), "names an invoice in another currency"),
            (resize("160"), "exceeds the invoice outstanding amount"),
        ]
        for write, reason in cases:
            refused = await _refusal(write)
            sentence = f"Payment allocation {reason}"
            assert str(refused) == f"Invalid payments.PaymentAllocation values: {sentence}"
            assert refused.field_errors == [{"field": "body", "message": sentence}]
            assert refused.code is None
            assert refused.params == {"entity": "payments.PaymentAllocation"}

        # Each refusal undid its write; a fitting change still lands.
        rows = await stored.fetch(
            "SELECT allocated_amount FROM payments.payment_allocation"
            " WHERE tenant_id = $1 AND parent_id = ANY($2::uuid[])",
            tenant_id,
            [payment_id, euro_id],
        )
        assert [Decimal(str(row["allocated_amount"])) for row in rows] == [Decimal(50)]
        resized = await resize("100")
        assert Decimal(str(resized["allocated_amount"])) == Decimal(100)
    finally:
        await transaction.rollback()
        await stored.close()


async def test_allocation_refusal_is_the_api_400(payments_tenants: dict[str, Any]) -> None:
    """Creating a payment that over-allocates an invoice reaches the hook: the 400."""
    app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, SALES, amount="100")
    response = await api_request(
        app,
        "POST",
        "/api/v1/resource/payments.PaymentEntry",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(payments_tenants["accounts"]["6700"]),
            "amount": "150",
            "currency_code": "USD",
            "allocations": [allocation(invoice, invoice_type="Sales Invoice", amount="101")],
        },
    )
    sentence = "Payment allocation exceeds the invoice outstanding amount"
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["type"] == "validation_error"
    assert body["detail"] == f"Invalid payments.PaymentAllocation values: {sentence}"
    assert body["errors"] == [{"field": "body", "message": sentence}]


async def _wait_for_lock(watcher: asyncpg.Connection, pid: int) -> None:
    for _ in range(200):
        waiting = await watcher.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE pid = $1 AND wait_event_type = 'Lock'",
            pid,
        )
        if int(waiting) > 0:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"session {pid} never blocked on a lock")


async def test_concurrent_allocations_cannot_exceed_the_payment(
    payments_tenants: dict[str, Any],
) -> None:
    """Two transactions allocating from one payment queue on the payment row.

    Each allocation fits the payment alone; together they exceed it. The
    second waits for the first's payment lock, then sees its committed row
    and is refused: the payment is never over-allocated.
    """
    tenants = payments_tenants
    tenant_id = tenants["tenant_id"]
    owner = tenants["users"]["admin"]["user_id"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    first_invoice = await submitted_invoice(app, SALES, amount="100")
    second_invoice = await submitted_invoice(app, SALES, amount="100")
    payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], amount="100", allocations=[]
    )
    payment_id = UUID(payment["id"])
    first, second, watcher = await connect_admin(), await connect_admin(), await connect_admin()
    try:
        first_tx, second_tx = first.transaction(), second.transaction()
        await first_tx.start()
        await insert(
            first,
            ALLOCATION_ROWS,
            _allocation_row(payment_id, first_invoice, "60", owner, idx=1),
            tenant_id=tenant_id,
        )

        async def allocate_second() -> None:
            await second_tx.start()
            await insert(
                second,
                ALLOCATION_ROWS,
                _allocation_row(payment_id, second_invoice, "60", owner, idx=2),
                tenant_id=tenant_id,
            )
            await second_tx.commit()

        waiter = await second.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(allocate_second())
        await _wait_for_lock(watcher, int(waiter))
        await first_tx.commit()
        with pytest.raises(errors.ValidationError, match="exceeds the payment amount"):
            await task
        await second_tx.rollback()
        total = await watcher.fetchval(
            "SELECT sum(allocated_amount) FROM payments.payment_allocation"
            " WHERE tenant_id = $1 AND parent_id = $2",
            tenant_id,
            payment_id,
        )
        assert Decimal(str(total)) == Decimal(60)
    finally:
        await first.close()
        await second.close()
        await watcher.close()


async def test_matched_statement_lines_are_locked(payments_tenants: dict[str, Any]) -> None:
    tenant_id = payments_tenants["tenant_id"]
    owner = payments_tenants["users"]["admin"]["user_id"]
    stored = await connect_admin()
    transaction = stored.transaction()
    await transaction.start()
    try:
        line_id, payment_id = uuid.uuid4(), uuid.uuid4()
        bank_id, statement_id = uuid.uuid4(), uuid.uuid4()
        # Seeded with plain SQL: the lock guards updates and deletes only.
        account = UUID(str(payments_tenants["accounts"]["6700"]))
        await stored.execute(
            "INSERT INTO payments.bank_account (id, tenant_id, name, bank_name, account)"
            " VALUES ($1, $2, 'BANK-GUARD', 'Guard Bank', $3)",
            bank_id,
            tenant_id,
            account,
        )
        await stored.execute(
            "INSERT INTO payments.bank_statement"
            " (id, tenant_id, name, bank_account, statement_date, imported_at)"
            " VALUES ($1, $2, 'BST-GUARD', $3, $4, now())",
            statement_id,
            tenant_id,
            bank_id,
            date(2026, 2, 28),
        )
        await stored.execute(
            "INSERT INTO payments.payment_entry"
            " (id, tenant_id, name, party, posting_date, payment_account, amount)"
            " VALUES ($1, $2, 'PAY-GUARD', 'Acme', $3, $4, 100)",
            payment_id,
            tenant_id,
            date(2026, 2, 10),
            account,
        )
        await stored.execute(
            "INSERT INTO payments.bank_statement_line"
            " (id, tenant_id, name, bank_account, statement, line_date, description,"
            "  amount, fingerprint, payment_entry, status, matched_amount, owner_id)"
            " VALUES ($1, $2, $3, $4, $5, $6, 'Deposit', 100, $7, $8, 'Matched', 100, $9)",
            line_id,
            tenant_id,
            f"BSL-GUARD-{line_id.hex[:8]}",
            bank_id,
            statement_id,
            date(2026, 2, 10),
            line_id.hex,
            payment_id,
            owner,
        )
        cases = [
            (
                update(
                    stored,
                    STATEMENT_LINE_ROWS,
                    line_id,
                    {"description": "edited"},
                    tenant_id=tenant_id,
                ),
                "Matched bank statement lines are locked",
            ),
            (
                delete(stored, STATEMENT_LINE_ROWS, line_id, tenant_id=tenant_id),
                "Matched bank statement lines are locked",
            ),
            (
                update(
                    stored,
                    STATEMENT_LINE_ROWS,
                    line_id,
                    {"payment_entry": None, "reference": "rewritten"},
                    tenant_id=tenant_id,
                ),
                "Only the payment link can change while un-matching",
            ),
        ]
        for write, sentence in cases:
            refused = await _refusal(write)
            assert str(refused) == f"Invalid payments.BankStatementLine values: {sentence}"
            assert refused.field_errors == [{"field": "body", "message": sentence}]
        unmatched = await update(
            stored,
            STATEMENT_LINE_ROWS,
            line_id,
            {"payment_entry": None, "status": "Unmatched", "matched_amount": Decimal(0)},
            tenant_id=tenant_id,
        )
        assert unmatched is not None
        assert unmatched["payment_entry"] is None
        edited = await update(
            stored,
            STATEMENT_LINE_ROWS,
            line_id,
            {"description": "free again"},
            tenant_id=tenant_id,
        )
        assert edited is not None
        assert edited["description"] == "free again"
    finally:
        await transaction.rollback()
        await stored.close()


async def test_an_allocation_does_not_wait_for_another_ones_foreign_key(
    payments_tenants: dict[str, Any],
) -> None:
    """Two allocations written at once must not deadlock on their payment.

    The foreign key of the other, still open, allocation holds ``KEY SHARE``
    on the payment. A ``FOR UPDATE`` in the guard would wait for it, and the
    other's guard for this one.
    """
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, SALES, amount="100")
    payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], amount="100", allocations=[]
    )
    payment_id = UUID(payment["id"])
    owner = tenants["users"]["admin"]["user_id"]
    other, conn = await connect_admin(), await connect_admin()
    try:
        async with other.transaction(), conn.transaction():
            await other.fetch(
                "SELECT 1 FROM payments.payment_entry WHERE id = $1 FOR KEY SHARE", payment_id
            )
            await conn.execute("SET LOCAL lock_timeout = '2s'")
            row = _allocation_row(payment_id, invoice, "60", owner, idx=1)
            assert await insert(conn, ALLOCATION_ROWS, row, tenant_id=tenants["tenant_id"])
    finally:
        await other.close()
        await conn.close()
