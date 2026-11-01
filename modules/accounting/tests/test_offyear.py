"""Off-year posting and date-scoped closing tests (issue #59 review, item 6).

Closing sums entries by posting date within the year's range — not by
the denormalised year link — so entries posted before the year existed
still close. Once any fiscal year exists, postings outside every year
are refused instead of silently escaping the close.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from accounting_helpers import api_request, app_for

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"
PERIOD = "accounting.FiscalPeriod"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def test_predated_entries_close_by_date(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "W-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "W-4000", "account_name": "Sales", "root_type": "Income"},
    )
    retained = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "W-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    # Posted before any fiscal year exists: the year link stays NULL.
    entry = await _create(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-03-10",
            "lines": [
                {"account": cash["id"], "debit": "80", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "80"},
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
    close = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert close.status_code == 200, close.text
    assert close.json()["closing_entry"] is not None

    # Unscoped: the predated income (posted before the year existed) is
    # zeroed by the closing journal, offset into retained earnings.
    trial = await api_request(admin_app, "GET", "/api/v1/accounting/trial_balance")
    assert trial.status_code == 200, trial.text
    nets = {
        row["account_code"]: Decimal(row["debit"]) - Decimal(row["credit"])
        for row in trial.json()["rows"]
    }
    assert nets["W-4000"] == Decimal(0)
    assert nets["W-3200"] == Decimal(-80)
    assert nets["W-1000"] == Decimal(80)


async def test_posting_outside_every_year_is_refused(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "N-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "N-4000", "account_name": "Sales", "root_type": "Income"},
    )
    await _create(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    entry = await _create(
        admin_app,
        ENTRY,
        {
            "posting_date": "2025-06-01",
            "lines": [
                {"account": cash["id"], "debit": "10", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    submit = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 400, submit.text
    assert "fiscal year" in submit.text.lower()
