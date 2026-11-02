"""Closing-rule tests (issue #59 review, items 3, 4, 5, 12, 15 and 16).

Closing state changes only through the module routes: `is_closed` is
read-only, periods have no generic create/delete grants, and the
database refuses deleting closed periods, editing their dates, and
deleting years that still have periods. Years close only with periods
generated and all shut, in tenant-wide calendar order; retained
earnings must be an enabled Equity leaf; year ranges are validated
before the range CHECK can 500.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_accounting_helpers import api_request, app_for, patch_doc, submit_entry

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"
PERIOD = "accounting.FiscalPeriod"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def test_period_state_changes_only_through_routes(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    year = await _create(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    generated = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert generated.status_code == 200, generated.text
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    first = sorted(periods.json()["items"], key=lambda row: row["start_date"])[0]

    patched = await api_request(
        manager_app,
        "PATCH",
        f"/api/v1/resource/{PERIOD}/{first['id']}",
        json={"version": first["version"], "is_closed": True},
    )
    assert patched.status_code == 400, patched.text

    created = await api_request(
        manager_app,
        "POST",
        f"/api/v1/resource/{PERIOD}",
        json={
            "fiscal_year": year["id"],
            "period_name": "2026-13",
            "start_date": "2026-12-01",
            "end_date": "2026-12-31",
        },
    )
    assert created.status_code == 403, created.text

    deleted = await api_request(
        manager_app, "DELETE", f"/api/v1/resource/{PERIOD}/{first['id']}", json={"version": 1}
    )
    assert deleted.status_code == 403, deleted.text

    closed = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{first['id']}/close"
    )
    assert closed.status_code == 200, closed.text
    # The close route bumps the row version (#274): re-read before patching.
    fresh = await api_request(admin_app, "GET", f"/api/v1/resource/{PERIOD}/{first['id']}")
    assert fresh.status_code == 200, fresh.text
    moved = await api_request(
        manager_app,
        "PATCH",
        f"/api/v1/resource/{PERIOD}/{first['id']}",
        json={"version": fresh.json()["version"], "end_date": "2026-01-30"},
    )
    assert moved.status_code == 400, moved.text


async def test_year_close_needs_periods_and_order(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    retained = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "O-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    year26 = await _create(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    empty_close = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year26['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert empty_close.status_code == 400, empty_close.text

    year27 = await _create(
        admin_app, YEAR, {"year_name": "FY27", "start_date": "2027-01-01", "end_date": "2027-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year26['id']}"
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year27['id']}"
    )
    periods27 = await api_request(
        admin_app,
        "GET",
        f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date",
    )
    jan27 = next(row for row in periods27.json()["items"] if row["period_name"] == "2027-01")
    early = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{jan27['id']}/close"
    )
    assert early.status_code == 400, early.text


async def test_year_ranges_are_validated(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    backwards = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{YEAR}",
        json={"year_name": "FY-BAD", "start_date": "2026-12-31", "end_date": "2026-01-01"},
    )
    assert backwards.status_code == 400, backwards.text
    century = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{YEAR}",
        json={"year_name": "FY-LONG", "start_date": "2026-01-01", "end_date": "2127-01-01"},
    )
    assert century.status_code == 400, century.text


async def test_retained_earnings_must_be_an_equity_leaf(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "R-4000", "account_name": "Sales", "root_type": "Income"},
    )
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "R-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    entry = await _create(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "10", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    submit = await submit_entry(admin_app, ENTRY, entry)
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

    refused = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={income['id']}",
    )
    assert refused.status_code == 400, refused.text


async def test_closing_flag_cannot_be_set_after_posting(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "K-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "K-4000", "account_name": "Sales", "root_type": "Income"},
    )
    entry = await _create(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "10", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    submit = await submit_entry(admin_app, ENTRY, entry)
    assert submit.status_code == 200, submit.text
    flagged = await patch_doc(admin_app, ENTRY, submit.json(), {"is_closing_entry": True})
    assert flagged.status_code == 400, flagged.text


async def test_create_with_closing_flag_is_refused(
    accounting_tenants: dict[str, Any],
) -> None:
    # The live exposure is create-with-flag (a forged flag would bypass
    # the closed-period guard): read-only fields never survive a create.
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "F-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "F-4000", "account_name": "Sales", "root_type": "Income"},
    )
    forged = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ENTRY}",
        json={
            "posting_date": "2026-02-01",
            "is_closing_entry": True,
            "lines": [
                {"account": cash["id"], "debit": "10", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    assert forged.status_code == 400, forged.text


async def test_year_status_route_exposes_closing_state(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    year = await _create(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    status = await api_request(admin_app, "GET", f"/api/v1/accounting/years/{year['id']}/status")
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["is_closed"] is False
    assert len(body["periods"]) == 12
    assert all(period["is_closed"] is False for period in body["periods"])
