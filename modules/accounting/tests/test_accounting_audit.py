"""Closing audit-trail tests (issue #59 review, tests item 4).

Reopening a period or a year writes `audit.change_log` rows carrying
the actor and the `is_closed` true→false diff. Closing and reopening
are Accounts Manager work: Accounts User gets 403 on period reopen,
year close and year reopen (period close was already covered).
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from test_accounting_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

PERIOD = "accounting.FiscalPeriod"
YEAR = "accounting.FiscalYear"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _audit_rows(tenant_id: UUID, entity: str, document_id: str) -> list[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        rows = await admin.fetch(
            "SELECT actor, action, diff FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = $2 AND document_id = $3"
            " ORDER BY created_at DESC",
            tenant_id,
            entity,
            UUID(document_id),
        )
        parsed = []
        for row in rows:
            item = dict(row)
            if isinstance(item["diff"], str):
                item["diff"] = json.loads(item["diff"])
            parsed.append(item)
        return parsed
    finally:
        await admin.close()


async def test_reopen_is_audit_logged_with_actor_and_diff(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    manager_id = accounting_tenants["users"]["manager"]["user_id"]
    year = await _create(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    first = sorted(periods.json()["items"], key=lambda row: row["start_date"])[0]
    closed = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{first['id']}/close"
    )
    assert closed.status_code == 200, closed.text
    reopened = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{first['id']}/reopen"
    )
    assert reopened.status_code == 200, reopened.text

    period_rows = await _audit_rows(tenant_id, "accounting.fiscal_period", first["id"])
    reopen_entries = [
        row
        for row in period_rows
        if isinstance(row["diff"], dict)
        and row["diff"].get("is_closed") == {"old": True, "new": False}
    ]
    assert reopen_entries, period_rows
    assert str(reopen_entries[0]["actor"]) == str(manager_id)

    # The year itself is audit-logged too: close then reopen it.
    for row in sorted(periods.json()["items"], key=lambda item: item["start_date"]):
        done = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{row['id']}/close"
        )
        assert done.status_code == 200, done.text
    retained = await _create(
        admin_app,
        "accounting.Account",
        {"account_code": "A-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    shut = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert shut.status_code == 200, shut.text
    opened = await api_request(manager_app, "POST", f"/api/v1/accounting/years/{year['id']}/reopen")
    assert opened.status_code == 200, opened.text
    year_rows = await _audit_rows(tenant_id, "accounting.fiscal_year", year["id"])
    year_reopens = [
        row
        for row in year_rows
        if isinstance(row["diff"], dict)
        and row["diff"].get("is_closed") == {"old": True, "new": False}
    ]
    assert year_reopens, year_rows
    assert str(year_reopens[0]["actor"]) == str(manager_id)


async def test_accounts_user_cannot_close_or_reopen(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    user_app = app_for(accounting_tenants["users"]["accounts_user"], ("Accounts User",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    retained = await _create(
        admin_app,
        "accounting.Account",
        {"account_code": "C-3200", "account_name": "Retained", "root_type": "Equity"},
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
    first = sorted(periods.json()["items"], key=lambda row: row["start_date"])[0]
    await api_request(manager_app, "POST", f"/api/v1/accounting/periods/{first['id']}/close")

    reopen = await api_request(user_app, "POST", f"/api/v1/accounting/periods/{first['id']}/reopen")
    assert reopen.status_code == 403, reopen.text
    close_year = await api_request(
        user_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert close_year.status_code == 403, close_year.text
    reopen_year = await api_request(
        user_app, "POST", f"/api/v1/accounting/years/{year['id']}/reopen"
    )
    assert reopen_year.status_code == 403, reopen_year.text
