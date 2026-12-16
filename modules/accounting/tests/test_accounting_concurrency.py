"""Concurrency tests (issue #59 review, items 7, 8, 11 and 13).

Two simultaneous connections prove the locks serialize instead of
racing: overlapping fiscal years block-then-fail, concurrent year
closes post exactly one closing journal, and postings vs. period close
block each other in both directions — the loser always sees the final
state. Blocking is proven by polling `pg_stat_activity` for the
waiter, not by a timeout that passes vacuously.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import asyncpg
import pytest
from erp_core import errors
from erp_core.sdk import insert, insert_many
from test_accounting_helpers import (
    ADMIN_DSN,
    FISCAL_YEAR_TABLE,
    GL_ENTRY_TABLE,
    api_request,
    app_for,
    create_doc,
    submit_entry,
)

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"
PERIOD = "accounting.FiscalPeriod"

START = "START TRANSACTION"
COMMIT = "COMMIT"
ROLLBACK = "ROLLBACK"


def _leg(
    name: str,
    account: str,
    posting_date: date,
    *,
    debit: int,
    credit: int,
    voucher: uuid.UUID,
    owner: Any,
) -> dict[str, Any]:
    """One ledger row for :data:`GL_ENTRY_TABLE` (a journal-entry voucher)."""
    return {
        "name": name,
        "account": uuid.UUID(account),
        "posting_date": posting_date,
        "debit": Decimal(debit),
        "credit": Decimal(credit),
        "source_entity": ENTRY,
        "source_id": voucher,
        "owner_id": owner,
    }


async def _wait_for_lock(admin: asyncpg.Connection, pid: int, timeout: float = 10.0) -> None:
    """Poll until `pid` blocks on a lock (fails loudly when it never does)."""
    deadline = timeout
    while deadline > 0:
        waiting = await admin.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE pid = $1 AND wait_event_type = 'Lock'",
            pid,
        )
        if int(waiting) > 0:
            return
        await asyncio.sleep(0.05)
        deadline -= 0.05
    raise AssertionError(f"session {pid} never blocked on a lock")


async def test_overlapping_years_serialize_and_fail(
    accounting_tenants: dict[str, Any],
) -> None:
    tenant_id = accounting_tenants["tenant_id"]
    first = await asyncpg.connect(ADMIN_DSN)
    second = await asyncpg.connect(ADMIN_DSN)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        first_tx, second_tx = first.transaction(), second.transaction()
        await first_tx.start()
        await insert(
            first,
            FISCAL_YEAR_TABLE,
            {
                "name": "FY-RACE-A",
                "year_name": "FY-RACE-A",
                "start_date": date(2040, 1, 1),
                "end_date": date(2040, 12, 31),
                "owner_id": tenant_id,
            },
            tenant_id=tenant_id,
        )

        async def overlapping() -> None:
            await second_tx.start()
            await insert(
                second,
                FISCAL_YEAR_TABLE,
                {
                    "name": "FY-RACE-B",
                    "year_name": "FY-RACE-B",
                    "start_date": date(2040, 6, 1),
                    "end_date": date(2041, 5, 31),
                    "owner_id": tenant_id,
                },
                tenant_id=tenant_id,
            )
            await second_tx.commit()

        waiter = await second.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(overlapping())
        await _wait_for_lock(admin, int(waiter))
        await first_tx.commit()
        with pytest.raises(errors.ValidationError):
            await task
        await second_tx.rollback()
    finally:
        await first.close()
        await second.close()
        await admin.close()

    check = await asyncpg.connect(ADMIN_DSN)
    try:
        names = {
            row["year_name"]
            for row in await check.fetch(
                "SELECT year_name FROM accounting.fiscal_year WHERE tenant_id = $1",
                tenant_id,
            )
        }
        assert "FY-RACE-A" in names
        assert "FY-RACE-B" not in names
    finally:
        await check.close()


async def _seed_closable_year(app: Any, manager_app: Any) -> dict[str, Any]:
    cash = await create_doc(
        app, ACCOUNT, {"account_code": "Q-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await create_doc(
        app,
        ACCOUNT,
        {"account_code": "Q-4000", "account_name": "Sales", "root_type": "Income"},
    )
    retained = await create_doc(
        app,
        ACCOUNT,
        {"account_code": "Q-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    entry = await create_doc(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "30", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "30"},
            ],
        },
    )
    submit = await submit_entry(app, ENTRY, entry)
    assert submit.status_code == 200, submit.text
    year = await create_doc(
        app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    for row in sorted(periods.json()["items"], key=lambda item: item["start_date"]):
        closed = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{row['id']}/close"
        )
        assert closed.status_code == 200, closed.text
    return {"year": year, "retained": retained, "entry": entry}


async def test_concurrent_year_close_posts_once(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two simultaneous closes post exactly one closing journal (item 11).

    Without the year-row lock both return 200 with different closing
    entries and two journals; with it, one wins and the loser returns
    no entry. `asyncio.gather` runs both POSTs on the hermetic app.
    """
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    seeded = await _seed_closable_year(admin_app, manager_app)
    year_id = seeded["year"]["id"]
    retained_id = seeded["retained"]["id"]

    async def close_once() -> Any:
        app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
        return await api_request(
            app,
            "POST",
            f"/api/v1/accounting/years/{year_id}/close?retained_earnings_account={retained_id}",
        )

    first, second = await asyncio.gather(close_once(), close_once())
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    entries = sorted(
        [first.json()["closing_entry"], second.json()["closing_entry"]],
        key=lambda value: value or "",
    )
    assert entries[0] is None
    assert entries[1] is not None

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        journals = await admin.fetch(
            "SELECT id FROM accounting.journal_entry"
            " WHERE tenant_id = $1 AND is_closing_entry AND deleted_at IS NULL",
            tenant_id,
        )
        assert len(journals) == 1
    finally:
        await admin.close()


async def test_concurrent_year_reopen_cancels_once(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two simultaneous reopens with cancel unwind exactly once."""
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    seeded = await _seed_closable_year(admin_app, manager_app)
    year_id = seeded["year"]["id"]
    retained_id = seeded["retained"]["id"]
    closed = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year_id}/close?retained_earnings_account={retained_id}",
    )
    assert closed.status_code == 200, closed.text
    closing_id = closed.json()["closing_entry"]
    assert closing_id is not None

    async def reopen_once() -> Any:
        app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
        return await api_request(
            app,
            "POST",
            f"/api/v1/accounting/years/{year_id}/reopen?cancel_closing_entry=true",
        )

    first, second = await asyncio.gather(reopen_once(), reopen_once())
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        reversals = await admin.fetch(
            "SELECT id FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_id = $2 AND is_reversal",
            tenant_id,
            uuid.UUID(closing_id),
        )
        # One reversal pair for the two closing legs — not two pairs.
        assert len(reversals) == 2
        year = await admin.fetchrow(
            "SELECT is_closed FROM accounting.fiscal_year WHERE id = $1", uuid.UUID(year_id)
        )
        assert year is not None
        assert not bool(year["is_closed"])
    finally:
        await admin.close()


async def test_concurrent_period_close_and_reopen(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two simultaneous closes agree; close+reopen ends in a valid state."""
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    year = await create_doc(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    first_id = min(periods.json()["items"], key=lambda item: item["start_date"])["id"]

    async def close_once() -> Any:
        app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
        return await api_request(app, "POST", f"/api/v1/accounting/periods/{first_id}/close")

    first, second = await asyncio.gather(close_once(), close_once())
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["is_closed"] is True
    assert second.json()["is_closed"] is True

    async def reopen_once() -> Any:
        app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
        return await api_request(app, "POST", f"/api/v1/accounting/periods/{first_id}/reopen")

    third, fourth = await asyncio.gather(reopen_once(), reopen_once())
    assert third.status_code == 200, third.text
    assert fourth.status_code == 200, fourth.text

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        shut = await admin.fetchval(
            "SELECT is_closed FROM accounting.fiscal_period WHERE id = $1",
            uuid.UUID(first_id),
        )
        assert shut is False
    finally:
        await admin.close()


async def test_posting_and_close_block_each_other(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await create_doc(
        admin_app, ACCOUNT, {"account_code": "L-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "L-4000", "account_name": "Sales", "root_type": "Income"},
    )
    year = await create_doc(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    february = next(row for row in periods.json()["items"] if row["period_name"] == "2026-02")
    voucher = uuid.uuid4()

    poster, closer, admin = (
        await asyncpg.connect(ADMIN_DSN),
        await asyncpg.connect(ADMIN_DSN),
        await asyncpg.connect(ADMIN_DSN),
    )
    try:
        # An in-flight posting holds the period row: the closer blocks.
        poster_tx = poster.transaction()
        await poster_tx.start()
        await insert_many(
            poster,
            GL_ENTRY_TABLE,
            [
                _leg(
                    "GLE-RACE-1",
                    cash["id"],
                    date(2026, 2, 10),
                    debit=10,
                    credit=0,
                    voucher=voucher,
                    owner=tenant_id,
                ),
                _leg(
                    "GLE-RACE-2",
                    income["id"],
                    date(2026, 2, 10),
                    debit=0,
                    credit=10,
                    voucher=voucher,
                    owner=tenant_id,
                ),
            ],
            tenant_id=tenant_id,
        )

        async def close_february() -> None:
            await closer.execute(START)
            await closer.execute(
                "SELECT is_closed FROM accounting.fiscal_period WHERE id = $1 FOR UPDATE",
                uuid.UUID(february["id"]),
            )
            await closer.execute(
                "UPDATE accounting.fiscal_period SET is_closed = true WHERE id = $1",
                uuid.UUID(february["id"]),
            )
            await closer.execute(COMMIT)

        waiter = await closer.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(close_february())
        await _wait_for_lock(admin, int(waiter))
        await poster_tx.commit()
        await task
        shut = await poster.fetchval(
            "SELECT is_closed FROM accounting.fiscal_period WHERE id = $1",
            uuid.UUID(february["id"]),
        )
        assert shut is True
    finally:
        await poster.close()
        await closer.close()
        await admin.close()

    late, guard, watcher = (
        await asyncpg.connect(ADMIN_DSN),
        await asyncpg.connect(ADMIN_DSN),
        await asyncpg.connect(ADMIN_DSN),
    )
    try:
        # A close in progress blocks the posting guard, which then sees
        # the closed flag and refuses instead of landing inside.
        await late.execute(START)
        await late.execute(
            "SELECT is_closed FROM accounting.fiscal_period WHERE id = $1 FOR UPDATE",
            uuid.UUID(february["id"]),
        )
        await late.execute(
            "UPDATE accounting.fiscal_period SET is_closed = false WHERE id = $1",
            uuid.UUID(february["id"]),
        )

        guard_tx = guard.transaction()

        async def post_late() -> None:
            await guard_tx.start()
            await insert_many(
                guard,
                GL_ENTRY_TABLE,
                [
                    _leg(
                        "GLE-RACE-3",
                        cash["id"],
                        date(2026, 2, 11),
                        debit=10,
                        credit=0,
                        voucher=uuid.uuid4(),
                        owner=tenant_id,
                    )
                ],
                tenant_id=tenant_id,
            )
            await guard_tx.commit()

        waiter = await guard.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(post_late())
        await _wait_for_lock(watcher, int(waiter))
        await late.execute(
            "UPDATE accounting.fiscal_period SET is_closed = true WHERE id = $1",
            uuid.UUID(february["id"]),
        )
        await late.execute(COMMIT)
        with pytest.raises(errors.ValidationError, match="closed period"):
            await task
        await guard_tx.rollback()
    finally:
        await late.close()
        await guard.close()
        await watcher.close()


async def test_first_years_of_an_empty_tenant_serialize_and_fail(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two first-year inserts: no year row exists to lock, the tenant row does."""
    tenant_id = accounting_tenants["other"]["tenant_id"]
    first = await asyncpg.connect(ADMIN_DSN)
    second = await asyncpg.connect(ADMIN_DSN)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        existing = await admin.fetchval(
            "SELECT count(*) FROM accounting.fiscal_year WHERE tenant_id = $1", tenant_id
        )
        assert existing == 0

        def year(name: str, start: date, end: date) -> dict[str, Any]:
            return {
                "name": name,
                "year_name": name,
                "start_date": start,
                "end_date": end,
                "owner_id": tenant_id,
            }

        first_tx, second_tx = first.transaction(), second.transaction()
        await first_tx.start()
        await insert(
            first,
            FISCAL_YEAR_TABLE,
            year("FY-EMPTY-A", date(2050, 1, 1), date(2050, 12, 31)),
            tenant_id=tenant_id,
        )

        async def overlapping() -> None:
            await second_tx.start()
            await insert(
                second,
                FISCAL_YEAR_TABLE,
                year("FY-EMPTY-B", date(2050, 3, 1), date(2051, 2, 28)),
                tenant_id=tenant_id,
            )
            await second_tx.commit()

        waiter = await second.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(overlapping())
        await _wait_for_lock(admin, int(waiter))
        await first_tx.commit()
        with pytest.raises(errors.ValidationError):
            await task
        await second_tx.rollback()
        names = {
            row["year_name"]
            for row in await admin.fetch(
                "SELECT year_name FROM accounting.fiscal_year WHERE tenant_id = $1", tenant_id
            )
        }
        assert names == {"FY-EMPTY-A"}
    finally:
        await first.close()
        await second.close()
        await admin.close()
