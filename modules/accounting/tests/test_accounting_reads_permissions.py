"""Accounting reads and permission matrix tests (issue #59).

Trial balance answers from posted entries with agreeing totals, the
subtree balance sums an account and its descendants (the first real
`descendant_of` user), Accounts User creates + submits but never closes,
Accounts Manager closes, Tenant Admin holds everything except ledger
writes (read-only for everyone), and Visitor is refused everywhere.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_accounting_helpers import api_request, app_for, submit_entry

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
BALANCE = "accounting.AccountBalance"
LEDGER = "accounting.GLEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_chart(app: Any) -> dict[str, dict[str, Any]]:
    root = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "B-1000",
            "account_name": "Assets",
            "root_type": "Asset",
            "is_group": True,
        },
    )
    cash = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "B-1100",
            "account_name": "Cash",
            "root_type": "Asset",
            "parent_account": root["id"],
            "account_type": "cash",
        },
    )
    bank = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "B-1110",
            "account_name": "Bank",
            "root_type": "Asset",
            "parent_account": root["id"],
            "account_type": "bank",
        },
    )
    income = await _create(
        app, ACCOUNT, {"account_code": "B-4000", "account_name": "Sales", "root_type": "Income"}
    )
    return {"root": root, "cash": cash, "bank": bank, "income": income}


async def _post(app: Any, lines: list[dict[str, Any]], posting_date: str = "2026-02-01") -> None:
    entry = await _create(app, ENTRY, {"posting_date": posting_date, "lines": lines})
    submit = await submit_entry(app, ENTRY, entry)
    assert submit.status_code == 200, submit.text


async def test_trial_balance_and_subtree_balance(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app)
    await _post(
        app,
        [
            {"account": chart["cash"]["id"], "debit": "100", "credit": "0"},
            {"account": chart["income"]["id"], "debit": "0", "credit": "100"},
        ],
    )
    await _post(
        app,
        [
            {"account": chart["bank"]["id"], "debit": "50", "credit": "0"},
            {"account": chart["income"]["id"], "debit": "0", "credit": "50"},
        ],
    )
    trial = await api_request(app, "GET", "/api/v1/accounting/trial_balance")
    assert trial.status_code == 200, trial.text
    body = trial.json()
    assert body["total_debit"] == body["total_credit"] == "150"
    codes = {row["account_code"] for row in body["rows"]}
    assert {"B-1100", "B-1110", "B-4000"} <= codes

    scoped = await api_request(app, "GET", "/api/v1/accounting/trial_balance?as_of=2026-01-01")
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["rows"] == []

    balance = await api_request(
        app, "GET", f"/api/v1/accounting/balance?account={chart['root']['id']}"
    )
    assert balance.status_code == 200, balance.text
    assert balance.json()["balance"] == "0"
    assert balance.json()["subtree_balance"] == "150"

    descendants = await api_request(
        app,
        "GET",
        "/api/v1/resource/accounting.Account"
        f'?filters={{"field":"parent_account","op":"descendant_of",'
        f'"value":"{chart["root"]["id"]}"}}',
    )
    assert descendants.status_code == 200, descendants.text
    found = {row["account_code"] for row in descendants.json()["items"]}
    assert {"B-1100", "B-1110"} <= found


async def test_nobody_can_write_the_ledger(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(admin_app)
    # Live, the ledger write guard answers exactly 403 (a 400 here
    # would also pass for a merely malformed body, hiding a wrongly
    # granted write).
    for user, roles in (
        ("admin", ("Tenant Admin",)),
        ("manager", ("Accounts Manager",)),
        ("accounts_user", ("Accounts User",)),
        ("visitor", ("Visitor",)),
    ):
        app = app_for(accounting_tenants["users"][user], roles)
        denied = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{LEDGER}",
            json={
                "account": chart["cash"]["id"],
                "posting_date": "2026-02-01",
                "debit": "1",
                "credit": "0",
            },
        )
        assert denied.status_code == 403, denied.text
    for user, roles in (("admin", ("Tenant Admin",)), ("manager", ("Accounts Manager",))):
        app = app_for(accounting_tenants["users"][user], roles)
        listed = await api_request(app, "GET", f"/api/v1/resource/{LEDGER}?limit=5")
        assert listed.status_code == 200, listed.text
        balances = await api_request(app, "GET", f"/api/v1/resource/{BALANCE}?limit=5")
        assert balances.status_code == 200, balances.text

    # Balances are never edited either: every write on the cache is
    # refused for clerks and visitors alike.
    for user, roles in (("accounts_user", ("Accounts User",)), ("visitor", ("Visitor",))):
        app = app_for(accounting_tenants["users"][user], roles)
        for method, path, body in (
            ("POST", f"/api/v1/resource/{LEDGER}", {"account": chart["cash"]["id"]}),
            (
                "PATCH",
                f"/api/v1/resource/{LEDGER}/00000000-0000-0000-0000-000000000000",
                {"version": 1},
            ),
            (
                "DELETE",
                f"/api/v1/resource/{LEDGER}/00000000-0000-0000-0000-000000000000",
                {"version": 1},
            ),
            ("POST", f"/api/v1/resource/{BALANCE}", {"account": chart["cash"]["id"]}),
            (
                "PATCH",
                f"/api/v1/resource/{BALANCE}/00000000-0000-0000-0000-000000000000",
                {"version": 1},
            ),
            (
                "DELETE",
                f"/api/v1/resource/{BALANCE}/00000000-0000-0000-0000-000000000000",
                {"version": 1},
            ),
        ):
            refused = await api_request(app, method, path, json=body)
            assert refused.status_code in (403, 404), refused.text


async def test_accounts_user_cannot_close_but_manager_can(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    user_app = app_for(accounting_tenants["users"]["accounts_user"], ("Accounts User",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    chart = await _seed_chart(admin_app)

    entry = await _create(
        user_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": chart["cash"]["id"], "debit": "10", "credit": "0"},
                {"account": chart["income"]["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    submit = await submit_entry(user_app, ENTRY, entry)
    assert submit.status_code == 200, submit.text

    year = await _create(
        admin_app,
        "accounting.FiscalYear",
        {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"},
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        admin_app, "GET", "/api/v1/resource/accounting.FiscalPeriod?limit=100&order_by=start_date"
    )
    first = sorted(periods.json()["items"], key=lambda row: row["start_date"])[0]
    refused = await api_request(user_app, "POST", f"/api/v1/accounting/periods/{first['id']}/close")
    assert refused.status_code == 403, refused.text
    allowed = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{first['id']}/close"
    )
    assert allowed.status_code == 200, allowed.text

    visitor_app = app_for(accounting_tenants["users"]["visitor"], ("Visitor",))
    trial = await api_request(visitor_app, "GET", "/api/v1/accounting/trial_balance")
    assert trial.status_code == 403, trial.text
