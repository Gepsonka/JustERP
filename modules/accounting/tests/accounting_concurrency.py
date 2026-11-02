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
from typing import Any

import asyncpg
import pytest
from accounting_helpers import ADMIN_DSN, api_request, app_for, submit_entry

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"
PERIOD = "accounting.FiscalPeriod"

START = "START TRANSACTION"
COMMIT = "COMMIT"
ROLLBACK = "ROLLBACK"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _wait_for_lock(admin: asyncpg.Connection, pid: int, timeout: float = 10.0) -> None:
    """Poll until `pid` blocks on a lock (fails loudly when it never does)."""
    deadline = timeout
    while deadline > 0:
        waiting = await admin.fetchval(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE pid = $1 AND wait_event_type = 'Lock'",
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
        await first.execute(START)
        await first.execute(
            "INSERT INTO accounting.fiscal_year"
            " (tenant_id, name, year_name, start_date, end_date, owner_id)"
            " VALUES ($1, 'FY-RACE-A', 'FY-RACE-A', '2040-01-01', '2040-12-31', $1)",
            tenant_id,
        )

        async def overlapping() -> None:
            await second.execute(START)
            await second.execute(
                "INSERT INTO accounting.fiscal_year"
                " (tenant_id, name, year_name, start_date, end_date, owner_id)"
                " VALUES ($1, 'FY-RACE-B', 'FY-RACE-B', '2040-06-01', '2041-05-31', $1)",
                tenant_id,
            )
            await second.execute(COMMIT)

        waiter = await second.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(overlapping())
        await _wait_for_lock(admin, int(waiter))
        await first.execute(COMMIT)
        with pytest.raises(asyncpg.RaiseError):
            await task
        await second.execute(ROLLBACK)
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
    cash = await _create(
        app, ACCOUNT, {"account_code": "Q-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        app,
        ACCOUNT,
        {"account_code": "Q-4000", "account_name": "Sales", "root_type": "Income"},
    )
    retained = await _create(
        app,
        ACCOUNT,
        {"account_code": "Q-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    entry = await _create(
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
    year = await _create(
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
            f"/api/v1/accounting/years/{year_id}/close"
            f"?retained_earnings_account={retained_id}",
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
        f"/api/v1/accounting/years/{year_id}/close"
        f"?retained_earnings_account={retained_id}",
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
        assert year is not None and not bool(year["is_closed"])
    finally:
        await admin.close()


async def test_concurrent_period_close_and_reopen(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two simultaneous closes agree; close+reopen ends in a valid state."""
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    year = await _create(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    first_id = sorted(periods.json()["items"], key=lambda item: item["start_date"])[0]["id"]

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
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "L-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "L-4000", "account_name": "Sales", "root_type": "Income"},
    )
    year = await _create(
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
        await poster.execute(START)
        await poster.execute(
            "INSERT INTO accounting.gl_entry"
            " (tenant_id, name, account, posting_date, debit, credit,"
            "  source_entity, source_id, owner_id)"
            " VALUES ($1, 'GLE-RACE-1', $2, '2026-02-10', 10, 0,"
            "  'accounting.JournalEntry', $3, $1),"
            " ($1, 'GLE-RACE-2', $4, '2026-02-10', 0, 10,"
            "  'accounting.JournalEntry', $3, $1)",
            tenant_id,
            uuid.UUID(cash["id"]),
            voucher,
            uuid.UUID(income["id"]),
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
        await poster.execute(COMMIT)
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

        async def post_late() -> None:
            await guard.execute(START)
            await guard.execute(
                "INSERT INTO accounting.gl_entry"
                " (tenant_id, name, account, posting_date, debit, credit,"
                "  source_entity, source_id, owner_id)"
                " VALUES ($1, 'GLE-RACE-3', $2, '2026-02-11', 10, 0,"
                "  'accounting.JournalEntry', $3, $1)",
                tenant_id,
                uuid.UUID(cash["id"]),
                uuid.uuid4(),
            )
            await guard.execute(COMMIT)

        waiter = await guard.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(post_late())
        await _wait_for_lock(watcher, int(waiter))
        await late.execute(
            "UPDATE accounting.fiscal_period SET is_closed = true WHERE id = $1",
            uuid.UUID(february["id"]),
        )
        await late.execute(COMMIT)
        with pytest.raises(asyncpg.RaiseError):
            await task
        await guard.execute(ROLLBACK)
    finally:
        await late.close()
        await guard.close()
        await watcher.close()
