"""Fiscal years and period closing tests (issue #59).

Overlapping years are refused at the database level, monthly periods
generate idempotently, closing requires every earlier period closed,
postings into a closed period are rejected in the database (not just
the API), year-end closing creates a balanced closing journal into
retained earnings, and reopening is explicit.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from test_accounting_helpers import ADMIN_DSN, api_request, app_for, create_doc, submit_entry

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"
PERIOD = "accounting.FiscalPeriod"


async def test_overlapping_years_are_refused(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    year = await create_doc(
        app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    assert year["year_name"] == "FY26"
    clash = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{YEAR}",
        json={"year_name": "FY26B", "start_date": "2026-06-01", "end_date": "2027-05-31"},
    )
    assert clash.status_code == 400, clash.text
    adjacent = await create_doc(
        app, YEAR, {"year_name": "FY27", "start_date": "2027-01-01", "end_date": "2027-12-31"}
    )
    assert adjacent["year_name"] == "FY27"


async def test_periods_close_in_order_and_block_postings(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    cash = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "C-1000", "account_name": "Cash", "root_type": "Asset"},
    )
    income = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "C-4000", "account_name": "Sales", "root_type": "Income"},
    )
    year = await create_doc(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    generated = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert generated.status_code == 200, generated.text
    assert len(generated.json()) == 12
    again = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert again.status_code == 200, again.text
    assert again.json() == []

    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    assert periods.status_code == 200, periods.text
    ordered = sorted(periods.json()["items"], key=lambda row: row["start_date"])
    assert len(ordered) == 12
    second = ordered[1]
    early_close = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{second['id']}/close"
    )
    assert early_close.status_code == 400, early_close.text

    first = ordered[0]
    closed = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{first['id']}/close"
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["is_closed"] is True

    entry = await create_doc(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-01-15",
            "lines": [
                {"account": cash["id"], "debit": "10", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    submit = await submit_entry(admin_app, ENTRY, entry)
    assert submit.status_code == 400, submit.text
    assert "closed" in submit.text.lower()

    reopened = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{first['id']}/reopen"
    )
    assert reopened.status_code == 200, reopened.text
    submit2 = await submit_entry(admin_app, ENTRY, entry)
    assert submit2.status_code == 200, submit2.text


async def test_year_end_closing_posts_closing_journal(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    cash = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "Y-1000", "account_name": "Cash", "root_type": "Asset"},
    )
    income = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "Y-4000", "account_name": "Sales", "root_type": "Income"},
    )
    expense = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "Y-5000", "account_name": "Rent", "root_type": "Expense"},
    )
    retained = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "Y-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    year = await create_doc(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    entry = await create_doc(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-03-10",
            "lines": [
                {"account": cash["id"], "debit": "100", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "100"},
            ],
        },
    )
    submit = await submit_entry(admin_app, ENTRY, entry)
    assert submit.status_code == 200, submit.text
    entry2 = await create_doc(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-04-10",
            "lines": [
                {"account": expense["id"], "debit": "30", "credit": "0"},
                {"account": cash["id"], "debit": "0", "credit": "30"},
            ],
        },
    )
    submit2 = await submit_entry(admin_app, ENTRY, entry2)
    assert submit2.status_code == 200, submit2.text

    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    for row in sorted(periods.json()["items"], key=lambda item: item["start_date"]):
        closed = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{row['id']}/close"
        )
        assert closed.status_code == 200, closed.text

    close = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert close.status_code == 200, close.text
    body = close.json()
    assert body["is_closed"] is True
    assert body["closing_entry"] is not None

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        flag = await admin.fetchval(
            "SELECT is_closing_entry FROM accounting.journal_entry"
            " WHERE id = $1 AND tenant_id = $2",
            UUID(body["closing_entry"]),
            accounting_tenants["tenant_id"],
        )
        assert flag is True
    finally:
        await admin.close()

    trial = await api_request(
        admin_app, "GET", f"/api/v1/accounting/trial_balance?fiscal_year={year['id']}"
    )
    assert trial.status_code == 200, trial.text
    nets = {
        row["account_code"]: Decimal(row["debit"]) - Decimal(row["credit"])
        for row in trial.json()["rows"]
    }
    assert nets["Y-4000"] == Decimal(0)
    assert nets["Y-5000"] == Decimal(0)
    assert nets["Y-3200"] == Decimal(-70)

    reopen = await api_request(manager_app, "POST", f"/api/v1/accounting/years/{year['id']}/reopen")
    assert reopen.status_code == 200, reopen.text
    assert reopen.json()["is_closed"] is False


async def test_the_year_close_posts_its_entry_under_a_journal_workflow(
    accounting_tenants: dict[str, Any],
) -> None:
    """The closing entry is computed, so closing the year submits it, on record (issue #410)."""
    tenant_id = accounting_tenants["tenant_id"]
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin", "Accounts Manager"))
    accounts = {
        root: await create_doc(
            app,
            ACCOUNT,
            {"account_code": f"W-{root}", "account_name": root, "root_type": root},
        )
        for root in ("Asset", "Income", "Equity")
    }
    year = await create_doc(
        app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    base = f"/api/v1/accounting/years/{year['id']}"
    await api_request(app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}")
    values = {
        "posting_date": "2026-03-10",
        "lines": [
            {"account": accounts["Asset"]["id"], "debit": "100", "credit": "0"},
            {"account": accounts["Income"]["id"], "debit": "0", "credit": "100"},
        ],
    }
    submitted = await submit_entry(app, ENTRY, await create_doc(app, ENTRY, values))
    assert submitted.status_code == 200, submitted.text
    workflow = {
        "workflow": "Journal approval",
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
        by_hand = await submit_entry(app, ENTRY, await create_doc(app, ENTRY, values))
        assert by_hand.status_code == 400, by_hand.text
        periods = await api_request(
            app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
        )
        for row in sorted(periods.json()["items"], key=lambda item: item["start_date"]):
            await api_request(app, "POST", f"/api/v1/accounting/periods/{row['id']}/close")
        closed = await api_request(
            app, "POST", f"{base}/close?retained_earnings_account={accounts['Equity']['id']}"
        )
        assert closed.status_code == 200, closed.text
        entry_id = UUID(closed.json()["closing_entry"])
        reopened = await api_request(app, "POST", f"{base}/reopen?cancel_closing_entry=true")
        assert reopened.status_code == 200, reopened.text
        stored = await admin.fetchrow(
            "SELECT docstatus, workflow_state FROM accounting.journal_entry WHERE id = $1",
            entry_id,
        )
        assert tuple(stored) == (2, "Reversed")
        rows = await admin.fetch(
            "SELECT diff->>'reason' AS reason FROM audit.change_log WHERE tenant_id = $1"
            " AND document_id = $2 AND action = 'workflow_skip' ORDER BY created_at",
            tenant_id,
            entry_id,
        )
        assert [row["reason"] for row in rows] == [
            "closing entry computed by the fiscal year close",
            "closing entry reversed by the fiscal year reopen",
        ]
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await admin.close()


async def test_year_close_and_reopen_do_not_wait_for_a_foreign_key(
    accounting_tenants: dict[str, Any],
) -> None:
    """A document written for the year holds ``KEY SHARE`` on it: no reason to wait."""
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    retained = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "K-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    year = await create_doc(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    generated = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert generated.status_code == 200, generated.text
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    for period in periods.json()["items"]:
        closed = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{period['id']}/close"
        )
        assert closed.status_code == 200, closed.text
    base = f"/api/v1/accounting/years/{year['id']}"
    other = await asyncpg.connect(ADMIN_DSN)
    try:
        for step in (f"close?retained_earnings_account={retained['id']}", "reopen"):
            async with other.transaction():
                await other.fetch(
                    "SELECT 1 FROM accounting.fiscal_year WHERE id = $1 FOR KEY SHARE", year["id"]
                )
                done = await asyncio.wait_for(
                    api_request(manager_app, "POST", f"{base}/{step}"), timeout=5
                )
            assert done.status_code == 200, (step, done.text)
    finally:
        await other.close()
