"""Concurrency tests (issue #59 review, items 7, 8 and 13).

Two simultaneous connections prove the locks serialize instead of
racing: overlapping fiscal years block-then-fail, a held year lock
excludes a second closer (double close stays idempotent with exactly
one closing journal), and postings vs. period close block each other in
both directions — the loser always sees the final state.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import asyncpg
import pytest
from accounting_helpers import ADMIN_DSN, api_request, app_for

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


async def _pair() -> tuple[asyncpg.Connection, asyncpg.Connection]:
    first = await asyncpg.connect(ADMIN_DSN)
    second = await asyncpg.connect(ADMIN_DSN)
    return first, second


async def test_overlapping_years_serialize_and_fail(
    accounting_tenants: dict[str, Any],
) -> None:
    tenant_id = accounting_tenants["tenant_id"]
    first, second = await _pair()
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

        task = asyncio.ensure_future(overlapping())
        # The second insert blocks on the tenant advisory lock instead of
        # committing past the first one.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
        await first.execute(COMMIT)
        with pytest.raises(asyncpg.RaiseError):
            await task
        await second.execute(ROLLBACK)
    finally:
        await first.close()
        await second.close()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        names = {
            row["year_name"]
            for row in await admin.fetch(
                "SELECT year_name FROM accounting.fiscal_year WHERE tenant_id = $1",
                tenant_id,
            )
        }
        assert "FY-RACE-A" in names
        assert "FY-RACE-B" not in names
    finally:
        await admin.close()


async def test_double_year_close_posts_once(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "Q-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "Q-4000", "account_name": "Sales", "root_type": "Income"},
    )
    retained = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "Q-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    entry = await _create(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "30", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "30"},
            ],
        },
    )
    submit = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 200, submit.text
    year = await _create(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    for row in sorted(periods.json()["items"], key=lambda item: item["start_date"]):
        closed = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{row['id']}/close"
        )
        assert closed.status_code == 200, closed.text

    first, second = await _pair()
    try:
        # The route locks the year row and re-checks: hold the lock here
        # and prove a second closer cannot slip in between.
        await first.execute(START)
        await first.fetchrow(
            "SELECT is_closed FROM accounting.fiscal_year WHERE id = $1 FOR UPDATE",
            uuid.UUID(year["id"]),
        )
        with pytest.raises(asyncpg.LockNotAvailableError):
            await second.execute(
                "SELECT is_closed FROM accounting.fiscal_year WHERE id = $1 FOR UPDATE NOWAIT",
                uuid.UUID(year["id"]),
            )
        await first.execute(ROLLBACK)
    finally:
        await first.close()
        await second.close()

    first_close = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert first_close.status_code == 200, first_close.text
    assert first_close.json()["closing_entry"] is not None
    second_close = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert second_close.status_code == 200, second_close.text
    assert second_close.json()["closing_entry"] is None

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

    poster, closer = await _pair()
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

        task = asyncio.ensure_future(close_february())
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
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

    late, guard = await _pair()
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

        task = asyncio.ensure_future(post_late())
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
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
