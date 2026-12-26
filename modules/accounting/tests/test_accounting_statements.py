"""Financial statement tests (issue #62, ARCHITECTURE.md §18).

Trial balance, profit and loss, balance sheet, period comparison,
drill-down, permissions and tenant isolation are exercised through the
API against real posted entries. Amounts are asserted as exact strings
(scale matters): every statement serializes the ledger's fixed two-place
base amounts.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core.testing import delete_identity_user
from test_accounting_helpers import api_request, app_for, create_doc, submit_entry

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"
PERIOD = "accounting.FiscalPeriod"
STATEMENTS = "/api/v1/accounting/statements"


async def _seed_chart(app: Any, tag: str = "S") -> dict[str, dict[str, Any]]:
    """A compact tree: assets, liabilities, equity, income and expense."""
    assets = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-1000",
            "account_name": "Assets",
            "root_type": "Asset",
            "is_group": True,
        },
    )
    cash = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-1100",
            "account_name": "Cash",
            "root_type": "Asset",
            "account_type": "cash",
            "parent_account": assets["id"],
        },
    )
    bank = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-1110",
            "account_name": "Bank",
            "root_type": "Asset",
            "account_type": "bank",
            "parent_account": assets["id"],
        },
    )
    receivable = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-1200",
            "account_name": "Receivable",
            "root_type": "Asset",
            "account_type": "receivable",
            "parent_account": assets["id"],
        },
    )
    liabilities = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-2000",
            "account_name": "Liabilities",
            "root_type": "Liability",
            "is_group": True,
        },
    )
    payable = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-2100",
            "account_name": "Payable",
            "root_type": "Liability",
            "account_type": "payable",
            "parent_account": liabilities["id"],
        },
    )
    equity = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-3000",
            "account_name": "Equity",
            "root_type": "Equity",
            "is_group": True,
        },
    )
    capital = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-3100",
            "account_name": "Capital",
            "root_type": "Equity",
            "parent_account": equity["id"],
        },
    )
    retained = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-3200",
            "account_name": "Retained earnings",
            "root_type": "Equity",
            "parent_account": equity["id"],
        },
    )
    income = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-4000",
            "account_name": "Income",
            "root_type": "Income",
            "is_group": True,
        },
    )
    sales = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-4100",
            "account_name": "Sales",
            "root_type": "Income",
            "parent_account": income["id"],
        },
    )
    consulting = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-4200",
            "account_name": "Consulting",
            "root_type": "Income",
            "parent_account": income["id"],
        },
    )
    expenses = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-5000",
            "account_name": "Expenses",
            "root_type": "Expense",
            "is_group": True,
        },
    )
    office = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": f"{tag}-5100",
            "account_name": "Office",
            "root_type": "Expense",
            "parent_account": expenses["id"],
        },
    )
    return {
        "assets": assets,
        "cash": cash,
        "bank": bank,
        "receivable": receivable,
        "liabilities": liabilities,
        "payable": payable,
        "equity": equity,
        "capital": capital,
        "retained": retained,
        "income": income,
        "sales": sales,
        "consulting": consulting,
        "expenses": expenses,
        "office": office,
    }


async def _post(
    app: Any,
    lines: list[dict[str, Any]],
    posting_date: str = "2026-01-15",
) -> dict[str, Any]:
    """Create and submit one balanced journal entry."""
    entry = await create_doc(app, ENTRY, {"posting_date": posting_date, "lines": lines})
    submitted = await submit_entry(app, ENTRY, entry)
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


def _line(account: dict[str, Any], debit: str = "0", credit: str = "0") -> dict[str, Any]:
    return {"account": account["id"], "debit": debit, "credit": credit}


async def test_trial_balance_has_opening_movement_and_closing(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "TB")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    await _post(
        app,
        [_line(chart["cash"], "50"), _line(chart["sales"], credit="50")],
        "2026-02-10",
    )

    response = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance?from_date=2026-02-01&to_date=2026-02-28",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "trial_balance"
    assert body["columns"] == [
        {
            "label": "2026-02-01 - 2026-02-28",
            "label_code": "range",
            "label_args": {"from": "2026-02-01", "to": "2026-02-28"},
            "start_date": "2026-02-01",
            "end_date": "2026-02-28",
        }
    ]
    rows = {row["account_code"]: row for row in body["rows"]}
    cash = rows["TB-1100"]
    assert cash["opening_debit"] == ["100.00"]
    assert cash["opening_credit"] == ["0.00"]
    assert cash["period_debit"] == ["50.00"]
    assert cash["period_credit"] == ["0.00"]
    assert cash["closing_debit"] == ["150.00"]
    assert cash["closing_net"] == ["150.00"]
    assert cash["is_group"] is False
    assert cash["depth"] == 1
    sales = rows["TB-4100"]
    assert sales["opening_credit"] == ["100.00"]
    assert sales["period_credit"] == ["50.00"]
    assert sales["closing_credit"] == ["150.00"]
    # The group subtotals its children; the tree order puts it first.
    assets = rows["TB-1000"]
    assert assets["is_group"] is True
    assert assets["depth"] == 0
    assert assets["closing_debit"] == ["150.00"]
    assert body["rows"][0]["account_code"] == "TB-1000"
    assert body["total_opening_debit"] == ["100.00"]
    assert body["total_opening_credit"] == ["100.00"]
    assert body["total_period_debit"] == ["50.00"]
    assert body["total_period_credit"] == ["50.00"]
    assert body["total_closing_debit"] == ["150.00"]
    assert body["total_closing_credit"] == ["150.00"]


async def test_trial_balance_comparison_and_custom_periods(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "TC")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    await _post(
        app,
        [_line(chart["cash"], "50"), _line(chart["sales"], credit="50")],
        "2026-02-10",
    )
    response = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance?from_date=2026-02-01&to_date=2026-02-28"
        "&compare=previous_period",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [column["label"] for column in body["columns"]] == [
        "2026-01-01 - 2026-01-31",
        "2026-02-01 - 2026-02-28",
    ]
    cash = next(row for row in body["rows"] if row["account_code"] == "TC-1100")
    assert cash["closing_debit"] == ["100.00", "150.00"]
    assert cash["changes"] == [None, {"absolute": "50.00", "percent": "50.00"}]

    custom = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance?periods=2026-01-01:2026-01-31&periods=2026-02-01:2026-02-28",
    )
    assert custom.status_code == 200, custom.text
    assert len(custom.json()["columns"]) == 2
    assert custom.json()["total_period_debit"] == ["100.00", "50.00"]


async def test_profit_and_loss_totals_groups_and_comparison(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "PL")
    await _post(
        app,
        [
            _line(chart["cash"], "100"),
            _line(chart["sales"], credit="70"),
            _line(chart["consulting"], credit="30"),
        ],
        "2026-01-10",
    )
    await _post(
        app,
        [_line(chart["office"], "20"), _line(chart["cash"], credit="20")],
        "2026-01-15",
    )
    await _post(
        app,
        [_line(chart["cash"], "50"), _line(chart["sales"], credit="50")],
        "2026-02-10",
    )
    await _post(
        app,
        [_line(chart["office"], "5"), _line(chart["cash"], credit="5")],
        "2026-02-15",
    )

    response = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-02-28",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    rows = {row["account_code"]: row for row in body["rows"]}
    assert rows["PL-4100"]["amounts"] == ["120.00"]
    assert rows["PL-4200"]["amounts"] == ["30.00"]
    assert rows["PL-4000"]["is_group"] is True
    assert rows["PL-4000"]["amounts"] == ["150.00"]
    assert rows["PL-5100"]["amounts"] == ["25.00"]
    assert rows["PL-5000"]["amounts"] == ["25.00"]
    assert body["income_total"] == ["150.00"]
    assert body["expense_total"] == ["25.00"]
    assert body["net_profit"] == ["125.00"]

    compared = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?periods=2026-01-01:2026-01-31&periods=2026-02-01:2026-02-28",
    )
    assert compared.status_code == 200, compared.text
    compared_body = compared.json()
    sales = next(row for row in compared_body["rows"] if row["account_code"] == "PL-4100")
    # The account exists in both periods; the amount columns stay aligned.
    assert sales["amounts"] == ["70.00", "50.00"]
    assert sales["changes"] == [None, {"absolute": "-20.00", "percent": "-28.57"}]
    consulting = next(row for row in compared_body["rows"] if row["account_code"] == "PL-4200")
    # Only January moved: the union of accounts still yields both columns.
    assert consulting["amounts"] == ["30.00", "0.00"]
    assert compared_body["net_profit"] == ["80.00", "45.00"]
    assert compared_body["net_profit_changes"] == [
        None,
        {"absolute": "-35.00", "percent": "-43.75"},
    ]
    sales_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['sales']['id']}"
        "&from_date=2026-01-01&to_date=2026-02-28",
    )
    assert sales_drill.status_code == 200, sales_drill.text
    assert sales_drill.json()["net"] == "-120.00"
    assert sales_drill.json()["statement_amount"] == "120.00"
    assert sales_drill.json()["statement_amount"] == rows["PL-4100"]["amounts"][0]


async def test_balance_sheet_balances_before_and_after_year_close(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    chart = await _seed_chart(app, "BS")
    year = await create_doc(
        app,
        YEAR,
        {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"},
    )
    generated = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert generated.status_code == 200, generated.text
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["capital"], credit="100")],
        "2026-01-02",
    )
    await _post(
        app,
        [_line(chart["cash"], "30"), _line(chart["sales"], credit="30")],
        "2026-01-10",
    )
    await _post(
        app,
        [_line(chart["office"], "10"), _line(chart["cash"], credit="10")],
        "2026-01-20",
    )

    early = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-01-05")
    assert early.status_code == 200, early.text
    early_body = early.json()
    assert early_body["total_assets"] == ["100.00"]
    assert early_body["current_earnings"] == ["0.00"]
    assert early_body["total_equity"] == ["100.00"]
    assert early_body["balanced"] is True
    assert early_body["difference"] == ["0.00"]

    response = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-01-31")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_assets"] == ["120.00"]
    assert body["total_liabilities"] == ["0.00"]
    assert body["current_earnings"] == ["20.00"]
    assert body["total_equity"] == ["120.00"]
    assert body["balanced"] is True
    assert body["difference"] == ["0.00"]
    rows = {row["account_code"]: row for row in body["rows"]}
    assert rows["BS-1100"]["amounts"] == ["120.00"]
    assert rows["BS-1000"]["amounts"] == ["120.00"]
    synthetic = [row for row in body["rows"] if row["synthetic"] == "current_earnings"]
    assert len(synthetic) == 1
    assert synthetic[0]["account_name"] == "Current year earnings"
    assert synthetic[0]["amounts"] == ["20.00"]

    capital_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['capital']['id']}&to_date=2026-01-31",
    )
    assert capital_drill.status_code == 200, capital_drill.text
    assert capital_drill.json()["net"] == "-100.00"
    assert capital_drill.json()["statement_amount"] == "100.00"
    assert capital_drill.json()["statement_amount"] == rows["BS-3100"]["amounts"][0]

    periods = await api_request(
        app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    assert periods.status_code == 200, periods.text
    for period in sorted(periods.json()["items"], key=lambda row: row["start_date"]):
        if period["fiscal_year"] != year["id"]:
            continue
        closed = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{period['id']}/close"
        )
        assert closed.status_code == 200, closed.text
    closed_year = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close"
        f"?retained_earnings_account={chart['retained']['id']}",
    )
    assert closed_year.status_code == 200, closed_year.text
    assert closed_year.json()["closing_entry"] is not None

    after = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-12-31")
    assert after.status_code == 200, after.text
    after_body = after.json()
    assert after_body["total_assets"] == ["120.00"]
    assert after_body["total_liabilities"] == ["0.00"]
    assert after_body["current_earnings"] == ["0.00"]
    assert after_body["total_equity"] == ["120.00"]
    assert after_body["balanced"] is True
    after_rows = {row["account_code"]: row for row in after_body["rows"]}
    assert after_rows["BS-3200"]["amounts"] == ["20.00"]


async def test_balance_sheet_comparison_and_empty_ledger(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "BE")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["capital"], credit="100")],
        "2026-03-10",
    )

    before = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-01-01")
    assert before.status_code == 200, before.text
    before_body = before.json()
    assert [row["synthetic"] for row in before_body["rows"]] == ["current_earnings"]
    assert before_body["rows"][0]["amounts"] == ["0.00"]
    assert before_body["total_assets"] == ["0.00"]
    assert before_body["balanced"] is True

    compared = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/balance_sheet?periods=2026-03-31&periods=2026-02-28",
    )
    assert compared.status_code == 200, compared.text
    compared_body = compared.json()
    assert [column["label"] for column in compared_body["columns"]] == [
        "As of 2026-03-31",
        "As of 2026-02-28",
    ]
    cash = next(row for row in compared_body["rows"] if row["account_code"] == "BE-1100")
    assert cash["amounts"] == ["100.00", "0.00"]
    assert cash["changes"] == [None, {"absolute": "-100.00", "percent": "-100.00"}]
    assert compared_body["total_assets"] == ["100.00", "0.00"]
    assert compared_body["balanced"] is True

    previous_year = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/balance_sheet?as_of=2026-03-31&compare=previous_year",
    )
    assert previous_year.status_code == 200, previous_year.text
    assert [column["label"] for column in previous_year.json()["columns"]] == [
        "As of 2025-03-31",
        "As of 2026-03-31",
    ]


async def test_drilldown_pages_entries_and_matches_the_statement(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "DD")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    second = await _post(
        app,
        [_line(chart["cash"], "40"), _line(chart["sales"], credit="40")],
        "2026-01-11",
    )
    await _post(
        app,
        [_line(chart["bank"], "10"), _line(chart["sales"], credit="10")],
        "2026-01-12",
    )

    statement = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert statement.status_code == 200, statement.text
    cash_row = next(row for row in statement.json()["rows"] if row["account_code"] == "DD-1100")
    group_row = next(row for row in statement.json()["rows"] if row["account_code"] == "DD-1000")
    cash = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['cash']['id']}"
        "&from_date=2026-01-01&to_date=2026-01-31&limit=1",
    )
    assert cash.status_code == 200, cash.text
    cash_body = cash.json()
    assert cash_body["total"] == 2
    assert cash_body["total_debit"] == "140.00"
    assert cash_body["total_credit"] == "0.00"
    assert cash_body["net"] == "140.00"
    assert cash_body["statement_amount"] == "140.00"
    assert cash_body["statement_amount"] == cash_row["closing_net"][0]
    assert len(cash_body["items"]) == 1
    assert cash_body["items"][0]["voucher"]["entity"] == ENTRY
    # Newest first: the second posting is on the first page.
    assert cash_body["items"][0]["voucher"]["id"] == second["id"]
    assert cash_body["items"][0]["voucher"]["name"] == second["name"]
    second_page = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['cash']['id']}"
        "&from_date=2026-01-01&to_date=2026-01-31&limit=1&offset=1",
    )
    assert second_page.status_code == 200, second_page.text
    assert len(second_page.json()["items"]) == 1
    assert second_page.json()["items"][0]["id"] != cash_body["items"][0]["id"]

    group = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['assets']['id']}"
        "&from_date=2026-01-01&to_date=2026-01-31",
    )
    assert group.status_code == 200, group.text
    assert group.json()["total"] == 3
    assert group.json()["net"] == "150.00"
    assert group.json()["statement_amount"] == "150.00"
    assert group.json()["statement_amount"] == group_row["closing_net"][0]
    assert group.json()["is_group"] is True

    other_account = await create_doc(
        app_for(accounting_tenants["other"], ("Tenant Admin",)),
        ACCOUNT,
        {"account_code": "OTH-9999", "account_name": "Other", "root_type": "Asset"},
    )
    foreign = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={other_account['id']}",
    )
    assert foreign.status_code == 404, foreign.text
    missing = await api_request(app, "GET", f"{STATEMENTS}/drilldown?account={uuid4()}")
    assert missing.status_code == 404, missing.text


async def test_statement_permissions_isolation_and_validation(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    user_app = app_for(accounting_tenants["users"]["accounts_user"], ("Accounts User",))
    visitor_app = app_for(accounting_tenants["users"]["visitor"], ("Visitor",))
    other_app = app_for(accounting_tenants["other"], ("Tenant Admin",))
    chart = await _seed_chart(app, "PV")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    other_chart = await _seed_chart(other_app, "OX")
    assert await _post(
        other_app,
        [_line(other_chart["cash"], "999"), _line(other_chart["sales"], credit="999")],
        "2026-01-10",
    )

    for path in (
        f"{STATEMENTS}/trial_balance?from_date=2026-01-01&to_date=2026-01-31",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
        f"{STATEMENTS}/balance_sheet?as_of=2026-01-31",
        f"{STATEMENTS}/drilldown?account={chart['cash']['id']}",
    ):
        denied = await api_request(visitor_app, "GET", path)
        assert denied.status_code == 403, (path, denied.text)
        allowed = await api_request(user_app, "GET", path)
        assert allowed.status_code == 200, (path, allowed.text)

    for path in (
        f"{STATEMENTS}/trial_balance/export?from_date=2026-01-01&to_date=2026-01-31",
        f"{STATEMENTS}/profit_loss/export?from_date=2026-01-01&to_date=2026-01-31",
        f"{STATEMENTS}/balance_sheet/export?as_of=2026-01-31",
    ):
        denied = await api_request(visitor_app, "GET", path)
        assert denied.status_code == 403, (path, denied.text)

    isolation = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert isolation.status_code == 200, isolation.text
    assert isolation.json()["income_total"] == ["100.00"]
    assert isolation.json()["net_profit"] == ["100.00"]

    bad_range = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-02-01&to_date=2026-01-01",
    )
    assert bad_range.status_code == 400, bad_range.text
    assert bad_range.json()["errors"][0]["field"] == "from_date"
    half_range = await api_request(app, "GET", f"{STATEMENTS}/profit_loss?from_date=2026-01-01")
    assert half_range.status_code == 400, half_range.text
    both = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31&fiscal_year={uuid4()}",
    )
    assert both.status_code == 400, both.text
    bad_compare = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31&compare=yesterday",
    )
    assert bad_compare.status_code == 400, bad_compare.text
    range_on_sheet = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/balance_sheet?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert range_on_sheet.status_code == 400, range_on_sheet.text
    unknown_year = await api_request(
        app, "GET", f"{STATEMENTS}/trial_balance?fiscal_year={uuid4()}"
    )
    assert unknown_year.status_code == 404, unknown_year.text


async def test_draft_and_cancelled_entries_are_excluded_and_reverse_out(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "CA")
    draft = await create_doc(
        app,
        ENTRY,
        {
            "posting_date": "2026-01-10",
            "lines": [_line(chart["cash"], "500"), _line(chart["sales"], credit="500")],
        },
    )
    assert draft["id"]
    submitted = await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-11",
    )
    before = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert before.status_code == 200, before.text
    assert before.json()["income_total"] == ["100.00"]

    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{submitted['id']}/actions/cancel",
        json={"version": submitted["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    after = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert after.status_code == 200, after.text
    assert after.json()["rows"] == []
    assert after.json()["income_total"] == ["0.00"]
    sheet = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-01-31")
    assert sheet.status_code == 200, sheet.text
    assert sheet.json()["balanced"] is True
    assert sheet.json()["total_assets"] == ["0.00"]


async def test_statement_csv_downloads(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "CS")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    trial = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance/export?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert trial.status_code == 200, trial.text
    assert trial.headers["content-type"].startswith("text/csv")
    assert trial.headers["content-disposition"] == 'attachment; filename="trial-balance.csv"'
    assert "CS-1100,Cash,Asset" in trial.text
    assert "Total" in trial.text

    profit = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss/export?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert profit.status_code == 200, profit.text
    assert "Net profit,Net,100.00" in profit.text
    sheet = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet/export?as_of=2026-01-31")
    assert sheet.status_code == 200, sheet.text
    assert "Total assets,Asset,100.00" in sheet.text


async def test_fiscal_year_and_period_selection(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    chart = await _seed_chart(app, "FY")
    year = await create_doc(
        app,
        YEAR,
        {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"},
    )
    generated = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert generated.status_code == 200, generated.text
    periods = await api_request(
        app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    january = next(row for row in periods.json()["items"] if row["period_name"] == "2026-01")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    await _post(
        app,
        [_line(chart["cash"], "50"), _line(chart["sales"], credit="50")],
        "2026-02-10",
    )

    by_year = await api_request(app, "GET", f"{STATEMENTS}/trial_balance?fiscal_year={year['id']}")
    assert by_year.status_code == 200, by_year.text
    assert by_year.json()["columns"] == [
        {
            "label": "FY26",
            "label_code": "range",
            "label_args": {"from": "2026-01-01", "to": "2026-12-31"},
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
        }
    ]
    assert by_year.json()["total_period_debit"] == ["150.00"]

    by_period = await api_request(
        app, "GET", f"{STATEMENTS}/profit_loss?fiscal_period={january['id']}"
    )
    assert by_period.status_code == 200, by_period.text
    assert by_period.json()["columns"] == [
        {
            "label": "2026-01",
            "label_code": "range",
            "label_args": {"from": "2026-01-01", "to": "2026-01-31"},
            "start_date": "2026-01-01",
            "end_date": "2026-01-31",
        }
    ]
    assert by_period.json()["income_total"] == ["100.00"]

    year_sheet = await api_request(
        app, "GET", f"{STATEMENTS}/balance_sheet?fiscal_year={year['id']}"
    )
    assert year_sheet.status_code == 200, year_sheet.text
    assert year_sheet.json()["columns"] == [
        {
            "label": "As of 2026-12-31",
            "label_code": "as_of",
            "label_args": {"date": "2026-12-31"},
            "start_date": None,
            "end_date": "2026-12-31",
        }
    ]

    previous = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?fiscal_year={year['id']}&compare=previous_year",
    )
    assert previous.status_code == 200, previous.text
    assert [column["label"] for column in previous.json()["columns"]] == [
        "2025-01-01 - 2025-12-31",
        "FY26",
    ]

    missing_period = await api_request(
        app, "GET", f"{STATEMENTS}/profit_loss?fiscal_period={uuid4()}"
    )
    assert missing_period.status_code == 404, missing_period.text
    other_app = app_for(accounting_tenants["other"], ("Tenant Admin",))
    foreign_year = await api_request(
        other_app, "GET", f"{STATEMENTS}/trial_balance?fiscal_year={year['id']}"
    )
    assert foreign_year.status_code == 404, foreign_year.text

    too_many = "&".join(
        f"periods=2026-{month:02d}-01:2026-{month:02d}-28" for month in range(1, 14)
    )
    over = await api_request(app, "GET", f"{STATEMENTS}/profit_loss?{too_many}")
    assert over.status_code == 400, over.text
    malformed = await api_request(app, "GET", f"{STATEMENTS}/profit_loss?periods=not-a-range")
    assert malformed.status_code == 400, malformed.text


@pytest.fixture
async def document_tenant(accounting_tenants: dict[str, Any]):
    """The bookkeeping tenant with invoicing and payments enabled, cleaned up."""
    import asyncpg
    from test_accounting_helpers import ADMIN_DSN

    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = accounting_tenants["tenant_id"]
    try:
        for module in ("invoicing", "payments"):
            installed = await admin.fetchval(
                "SELECT 1 FROM meta.installed_module WHERE name = $1", module
            )
            if installed is None:
                raise RuntimeError(
                    f"{module} is not installed: the statement reconciliation test"
                    " must run against a build with invoicing and payments"
                )
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
                tenant_id,
                module,
            )
        yield accounting_tenants
    finally:
        try:
            async with admin.transaction():
                await admin.execute("SET LOCAL session_replication_role = 'replica'")
                for table in (
                    "payments.payment_allocation",
                    "payments.payment_entry",
                    "payments.payment_settings",
                    "invoicing.sales_invoice_line",
                    "invoicing.purchase_invoice_line",
                    "invoicing.sales_invoice",
                    "invoicing.purchase_invoice",
                    "invoicing.invoice_settings",
                ):
                    await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
        finally:
            await admin.close()


async def test_statements_reconcile_with_invoices_and_payments(
    document_tenant: dict[str, Any],
) -> None:
    """The Phase 3 exit criterion, end to end with real source documents."""
    tenants = document_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "DOC")
    invoice = await create_doc(
        app,
        "invoicing.SalesInvoice",
        {
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "currency_code": "USD",
            "lines": [{"item": "Service", "qty": "1", "rate": "100", "tax_rate": "0"}],
        },
    )
    submitted = await api_request(
        app,
        "POST",
        f"/api/v1/resource/invoicing.SalesInvoice/{invoice['id']}/actions/submit",
        json={"version": invoice["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["outstanding_amount"] == "100.00"

    payment = await create_doc(
        app,
        "payments.PaymentEntry",
        {
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": chart["bank"]["id"],
            "amount": "40",
            "currency_code": "USD",
            "allocations": [
                {
                    "invoice_type": "Sales Invoice",
                    "invoice": invoice["id"],
                    "invoice_name": invoice["name"],
                    "allocated_amount": "40",
                }
            ],
        },
    )
    paid = await api_request(
        app,
        "POST",
        f"/api/v1/resource/payments.PaymentEntry/{payment['id']}/actions/submit",
        json={"version": payment["version"]},
    )
    assert paid.status_code == 200, paid.text

    outstanding = await api_request(
        app, "GET", f"/api/v1/resource/invoicing.SalesInvoice/{invoice['id']}"
    )
    assert outstanding.json()["outstanding_amount"] == "60.00"

    # A purchase invoice adds the payable side: 80 outstanding, expense 80.
    purchase = await create_doc(
        app,
        "invoicing.PurchaseInvoice",
        {
            "supplier": "SUP",
            "posting_date": "2026-02-12",
            "currency_code": "USD",
            "lines": [{"item": "Rent", "qty": "1", "rate": "80", "tax_rate": "0"}],
        },
    )
    purchase_submitted = await api_request(
        app,
        "POST",
        f"/api/v1/resource/invoicing.PurchaseInvoice/{purchase['id']}/actions/submit",
        json={"version": purchase["version"]},
    )
    assert purchase_submitted.status_code == 200, purchase_submitted.text
    payable = await api_request(
        app, "GET", f"/api/v1/resource/invoicing.PurchaseInvoice/{purchase['id']}"
    )
    assert payable.json()["outstanding_amount"] == "80.00"

    profit = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-02-01&to_date=2026-02-28",
    )
    assert profit.status_code == 200, profit.text
    assert profit.json()["income_total"] == ["100.00"]
    assert profit.json()["expense_total"] == ["80.00"]
    assert profit.json()["net_profit"] == ["20.00"]

    sheet = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-02-28")
    assert sheet.status_code == 200, sheet.text
    sheet_body = sheet.json()
    rows = {row["account_code"]: row for row in sheet_body["rows"]}
    assert rows["DOC-1200"]["amounts"] == ["60.00"]
    assert rows["DOC-1110"]["amounts"] == ["40.00"]
    assert rows["DOC-2100"]["amounts"] == ["80.00"]
    assert rows["DOC-1200"]["amounts"] == [outstanding.json()["outstanding_amount"]]
    assert rows["DOC-2100"]["amounts"] == [payable.json()["outstanding_amount"]]
    assert sheet_body["total_assets"] == ["100.00"]
    assert sheet_body["total_liabilities"] == ["80.00"]
    assert sheet_body["current_earnings"] == ["20.00"]
    assert sheet_body["total_equity"] == ["20.00"]
    assert sheet_body["balanced"] is True

    trial = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance?from_date=2026-02-01&to_date=2026-02-28",
    )
    assert trial.status_code == 200, trial.text
    assert trial.json()["total_period_debit"] == trial.json()["total_period_credit"]
    trial_rows = {row["account_code"]: row for row in trial.json()["rows"]}
    assert trial_rows["DOC-1200"]["closing_debit"] == ["60.00"]
    assert trial_rows["DOC-1200"]["closing_debit"] == rows["DOC-1200"]["amounts"]
    assert trial_rows["DOC-2100"]["closing_credit"] == ["80.00"]
    assert trial_rows["DOC-2100"]["closing_credit"] == rows["DOC-2100"]["amounts"]
    assert trial_rows["DOC-4100"]["closing_credit"] == profit.json()["income_total"]
    assert trial_rows["DOC-5100"]["closing_debit"] == profit.json()["expense_total"]

    receivable_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['receivable']['id']}"
        "&from_date=2026-02-01&to_date=2026-02-28",
    )
    assert receivable_drill.status_code == 200, receivable_drill.text
    receivable_items = receivable_drill.json()["items"]
    sales_item = next(
        item for item in receivable_items if item["voucher"]["entity"] == "invoicing.SalesInvoice"
    )
    payment_item = next(
        item for item in receivable_items if item["voucher"]["entity"] == "payments.PaymentEntry"
    )
    assert sales_item["voucher"]["name"] == invoice["name"]
    assert payment_item["voucher"]["name"] == payment["name"]
    bank_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['bank']['id']}"
        "&from_date=2026-02-01&to_date=2026-02-28",
    )
    assert bank_drill.status_code == 200, bank_drill.text
    assert bank_drill.json()["items"][0]["voucher"]["entity"] == "payments.PaymentEntry"
    assert bank_drill.json()["items"][0]["voucher"]["name"] == payment["name"]
    payable_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['payable']['id']}"
        "&from_date=2026-02-01&to_date=2026-02-28",
    )
    assert payable_drill.status_code == 200, payable_drill.text
    assert payable_drill.json()["net"] == "-80.00"
    assert payable_drill.json()["statement_amount"] == "80.00"
    assert payable_drill.json()["statement_amount"] == rows["DOC-2100"]["amounts"][0]
    assert payable_drill.json()["items"][0]["voucher"]["entity"] == "invoicing.PurchaseInvoice"
    assert payable_drill.json()["items"][0]["voucher"]["name"] == purchase["name"]
    expense_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['office']['id']}"
        "&from_date=2026-02-01&to_date=2026-02-28&exclude_closing=true",
    )
    assert expense_drill.status_code == 200, expense_drill.text
    assert expense_drill.json()["net"] == "80.00"
    assert expense_drill.json()["statement_amount"] == "80.00"

    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/payments.PaymentEntry/{payment['id']}/actions/cancel",
        json={"version": paid.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    restored = await api_request(
        app, "GET", f"/api/v1/resource/invoicing.SalesInvoice/{invoice['id']}"
    )
    assert restored.json()["outstanding_amount"] == "100.00"
    after_cancel = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-02-28")
    after_rows = {row["account_code"]: row for row in after_cancel.json()["rows"]}
    assert after_rows["DOC-1200"]["amounts"] == ["100.00"]
    assert "DOC-1110" not in after_rows
    assert after_cancel.json()["total_assets"] == ["100.00"]
    assert after_cancel.json()["total_liabilities"] == ["80.00"]
    assert after_cancel.json()["current_earnings"] == ["20.00"]
    assert after_cancel.json()["balanced"] is True

    invoice_cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/invoicing.SalesInvoice/{invoice['id']}/actions/cancel",
        json={"version": restored.json()["version"]},
    )
    assert invoice_cancelled.status_code == 200, invoice_cancelled.text
    sales_gone = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-02-28")
    assert sales_gone.json()["total_assets"] == ["0.00"]
    assert sales_gone.json()["total_liabilities"] == ["80.00"]
    assert sales_gone.json()["current_earnings"] == ["-80.00"]
    assert sales_gone.json()["balanced"] is True

    purchase_cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/invoicing.PurchaseInvoice/{purchase['id']}/actions/cancel",
        json={"version": purchase_submitted.json()["version"]},
    )
    assert purchase_cancelled.status_code == 200, purchase_cancelled.text
    empty = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-02-28")
    assert empty.json()["total_assets"] == ["0.00"]
    assert empty.json()["total_liabilities"] == ["0.00"]
    assert empty.json()["current_earnings"] == ["0.00"]
    assert empty.json()["balanced"] is True


async def test_multicurrency_postings_sum_exactly(
    fx_tenant: dict[str, Any],
) -> None:
    app = app_for(fx_tenant["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "FX")
    await _post(
        app,
        [
            {
                "account": chart["cash"]["id"],
                "debit": "6.67",
                "credit": "0",
                "transaction_currency": "JPY",
                "transaction_amount": "1000",
                "exchange_rate": "0.006666",
            },
            _line(chart["sales"], credit="6.67"),
        ],
        "2026-02-10",
    )
    await _post(
        app,
        [
            {
                "account": chart["cash"]["id"],
                "debit": "3.06",
                "credit": "0",
                "transaction_currency": "KWD",
                "transaction_amount": "1.234",
                "exchange_rate": "2.4801",
            },
            _line(chart["sales"], credit="3.06"),
        ],
        "2026-02-11",
    )
    profit = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-02-01&to_date=2026-02-28",
    )
    assert profit.status_code == 200, profit.text
    assert profit.json()["income_total"] == ["9.73"]
    assert profit.json()["net_profit"] == ["9.73"]
    trial = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance?from_date=2026-02-01&to_date=2026-02-28",
    )
    cash = next(row for row in trial.json()["rows"] if row["account_code"] == "FX-1100")
    assert cash["period_debit"] == ["9.73"]
    assert trial.json()["total_period_debit"] == ["9.73"]
    assert trial.json()["total_period_credit"] == ["9.73"]
    sheet = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-02-28")
    assert sheet.json()["total_assets"] == ["9.73"]
    assert sheet.json()["balanced"] is True


class _CountingConnection:
    """Asyncpg proxy counting queries, for the statement query-count proof."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls = 0

    async def fetch(self, query: str, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return await self.inner.fetch(query, *args, **kwargs)

    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return await self.inner.fetchrow(query, *args, **kwargs)

    async def fetchval(self, query: str, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return await self.inner.fetchval(query, *args, **kwargs)


async def test_statement_query_count_does_not_grow_with_accounts(
    accounting_tenants: dict[str, Any],
) -> None:
    import asyncpg
    from erp_accounting.statements import (
        StatementPeriod,
        balance_sheet,
        profit_and_loss,
        trial_balance,
    )
    from test_accounting_helpers import ADMIN_DSN

    tenant_id = accounting_tenants["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        async with admin.transaction():
            for index in range(300):
                await admin.execute(
                    "INSERT INTO accounting.account"
                    " (tenant_id, name, account_code, account_name, root_type,"
                    "  account_type, is_group, owner_id)"
                    " VALUES ($1, $2, $3, $4, 'Asset', 'none', false, $5)",
                    tenant_id,
                    f"PERF-ACC-{index}",
                    f"P-{index:04d}",
                    f"Perf {index}",
                    accounting_tenants["users"]["admin"]["user_id"],
                )
            ids = await admin.fetch(
                "SELECT id FROM accounting.account WHERE tenant_id = $1"
                " AND account_code LIKE 'P-%' ORDER BY account_code",
                tenant_id,
            )
            entries: list[tuple[Any, ...]] = []
            for index in range(1000):
                voucher = uuid4()
                debit_account = ids[index % len(ids)]["id"]
                credit_account = ids[(index + 1) % len(ids)]["id"]
                entries.append(
                    (
                        tenant_id,
                        f"GLE-PERF-{index}-D",
                        debit_account,
                        date(2026, 1, 10),
                        Decimal(1),
                        Decimal(0),
                        "accounting.JournalEntry",
                        voucher,
                        tenant_id,
                    )
                )
                entries.append(
                    (
                        tenant_id,
                        f"GLE-PERF-{index}-C",
                        credit_account,
                        date(2026, 1, 10),
                        Decimal(0),
                        Decimal(1),
                        "accounting.JournalEntry",
                        voucher,
                        tenant_id,
                    )
                )
            await admin.executemany(
                "INSERT INTO accounting.gl_entry"
                " (tenant_id, name, account, posting_date, debit, credit,"
                "  source_entity, source_id, owner_id)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
                entries,
            )
        period = StatementPeriod(
            label="2026-01", start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
        )
        as_of = StatementPeriod(
            label="As of 2026-01-31", start_date=None, end_date=date(2026, 1, 31)
        )
        counting = _CountingConnection(admin)
        first_trial = await trial_balance(counting, tenant_id=tenant_id, periods=(period,))
        first_trial_calls = counting.calls
        counting = _CountingConnection(admin)
        first_profit = await profit_and_loss(counting, tenant_id=tenant_id, periods=(period,))
        first_profit_calls = counting.calls
        counting = _CountingConnection(admin)
        first_sheet = await balance_sheet(counting, tenant_id=tenant_id, periods=(as_of,))
        first_sheet_calls = counting.calls
        assert first_trial.total_period_debit == (Decimal("1000.00"),)
        assert first_trial.total_period_credit == (Decimal("1000.00"),)
        assert first_profit.income_total == (Decimal("0.00"),)
        assert first_sheet.total_assets == (Decimal("0.00"),)

        async with admin.transaction():
            for index in range(300, 400):
                await admin.execute(
                    "INSERT INTO accounting.account"
                    " (tenant_id, name, account_code, account_name, root_type,"
                    "  account_type, is_group, owner_id)"
                    " VALUES ($1, $2, $3, $4, 'Asset', 'none', false, $5)",
                    tenant_id,
                    f"PERF-ACC-{index}",
                    f"P-{index:04d}",
                    f"Perf {index}",
                    accounting_tenants["users"]["admin"]["user_id"],
                )
        counting = _CountingConnection(admin)
        second_trial = await trial_balance(counting, tenant_id=tenant_id, periods=(period,))
        second_trial_calls = counting.calls
        counting = _CountingConnection(admin)
        second_profit = await profit_and_loss(counting, tenant_id=tenant_id, periods=(period,))
        second_profit_calls = counting.calls
        counting = _CountingConnection(admin)
        second_sheet = await balance_sheet(counting, tenant_id=tenant_id, periods=(as_of,))
        second_sheet_calls = counting.calls
        assert second_trial_calls == first_trial_calls
        assert second_profit_calls == first_profit_calls
        assert second_sheet_calls == first_sheet_calls
        assert second_trial.total_period_debit == first_trial.total_period_debit
        assert second_profit.income_total == first_profit.income_total
        assert second_sheet.total_assets == first_sheet.total_assets
    finally:
        await admin.close()


async def test_statement_service_accepts_plain_period_mappings(
    accounting_tenants: dict[str, Any],
) -> None:
    """Modules without erp_accounting pass plain mappings through ctx.services."""
    import asyncpg
    from erp_accounting.service import PostingService
    from test_accounting_helpers import ADMIN_DSN

    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "SVC")
    await _post(
        app,
        [_line(chart["cash"], "80"), _line(chart["sales"], credit="80")],
        "2026-01-10",
    )
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        report = await PostingService().get_profit_and_loss(
            admin,
            tenant_id=accounting_tenants["tenant_id"],
            periods=[
                {
                    "label": "January",
                    "start_date": "2026-01-01",
                    "end_date": "2026-01-31",
                }
            ],
        )
        assert report.periods[0].label == "January"
        assert report.income_total == (Decimal("80.00"),)
        sheet = await PostingService().get_balance_sheet(
            admin,
            tenant_id=accounting_tenants["tenant_id"],
            periods=[
                {
                    "start_date": None,
                    "end_date": date(2026, 1, 31),
                }
            ],
        )
        assert sheet.periods[0].label == "As of 2026-01-31"
        assert sheet.balanced == (True,)
    finally:
        await admin.close()


async def test_statements_need_ledger_read_not_just_balance_read(
    accounting_tenants: dict[str, Any],
) -> None:
    """The statement routes guard on accounting.GLEntry, not AccountBalance."""
    import asyncpg
    from erp_core.metadata.compiler import invalidate_all_cached
    from test_accounting_helpers import ADMIN_DSN, add_user

    admin = await asyncpg.connect(ADMIN_DSN)
    role = f"Statement Balance Reader {uuid4().hex[:8]}"
    try:
        reader = await add_user(admin, accounting_tenants["tenant_id"], "reader", role)
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module, can_read)"
            " VALUES ('accounting.AccountBalance', $1, 0, 'accounting', true)",
            role,
        )
        invalidate_all_cached()
        reader_app = app_for(reader, (role,))
        # The old trial-balance route keeps its AccountBalance read gate...
        old = await api_request(reader_app, "GET", "/api/v1/accounting/trial_balance")
        assert old.status_code == 200, old.text
        # ...but every financial statement, drill-down and CSV export needs
        # read on the ledger itself.
        for path in (
            f"{STATEMENTS}/trial_balance?from_date=2026-01-01&to_date=2026-01-31",
            f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
            f"{STATEMENTS}/balance_sheet?as_of=2026-01-31",
            f"{STATEMENTS}/drilldown?account={uuid4()}",
            f"{STATEMENTS}/trial_balance/export?from_date=2026-01-01&to_date=2026-01-31",
            f"{STATEMENTS}/profit_loss/export?from_date=2026-01-01&to_date=2026-01-31",
            f"{STATEMENTS}/balance_sheet/export?as_of=2026-01-31",
        ):
            denied = await api_request(reader_app, "GET", path)
            assert denied.status_code == 403, (path, denied.text)
            assert denied.json()["detail"] == "You do not have read access to accounting.GLEntry."
    finally:
        await admin.execute("DELETE FROM meta.permission WHERE role = $1", role)
        await admin.execute("DELETE FROM core.user_role WHERE user_id = $1", reader["user_id"])
        await admin.execute('DELETE FROM core."user" WHERE id = $1', reader["user_id"])
        await delete_identity_user(admin, reader["user_id"])
        invalidate_all_cached()
        await admin.close()


@pytest.mark.parametrize(
    ("role", "may_export"),
    [("Tenant Admin", True), ("Accounts Manager", True), ("Accounts User", False)],
)
async def test_a_statement_file_needs_the_export_right(
    accounting_tenants: dict[str, Any], role: str, may_export: bool
) -> None:
    """Whoever reads the ledger reads the statements; the CSV is an export (issue #492)."""
    app = app_for(accounting_tenants["users"]["visitor"], (role,))
    for kind, query in (
        ("trial_balance", "from_date=2026-01-01&to_date=2026-01-31"),
        ("profit_loss", "from_date=2026-01-01&to_date=2026-01-31"),
        ("balance_sheet", "as_of=2026-01-31"),
    ):
        shown = await api_request(app, "GET", f"{STATEMENTS}/{kind}?{query}")
        assert shown.status_code == 200, shown.text
        assert shown.json()["can_export"] is may_export
        file = await api_request(app, "GET", f"{STATEMENTS}/{kind}/export?{query}")
        assert file.status_code == (200 if may_export else 403), (kind, file.text)


async def test_balance_sheet_flags_an_unbalanced_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The accounting-equation check is computed, not assumed."""
    from erp_accounting import statements

    cash = statements._Account(
        id=uuid4(),
        code="1000",
        name="Cash",
        root_type="Asset",
        account_type="cash",
        parent=None,
        is_group=False,
    )
    capital = statements._Account(
        id=uuid4(),
        code="3000",
        name="Capital",
        root_type="Equity",
        account_type="none",
        parent=None,
        is_group=False,
    )

    async def fake_accounts(connection: Any, *, tenant_id: Any) -> dict[Any, Any]:
        return {cash.id: cash, capital.id: capital}

    async def fake_sums(
        connection: Any, *, tenant_id: Any, periods: Any
    ) -> dict[Any, list[tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]]]:
        return {
            cash.id: [(Decimal(0), Decimal(0), Decimal(100), Decimal(0), Decimal(100), Decimal(0))],
            capital.id: [
                (Decimal(0), Decimal(0), Decimal(0), Decimal(90), Decimal(0), Decimal(90))
            ],
        }

    async def fake_ranges(connection: Any, *, tenant_id: Any) -> tuple[Any, ...]:
        return ()

    monkeypatch.setattr(statements, "_load_accounts", fake_accounts)
    monkeypatch.setattr(statements, "_movement_sums", fake_sums)
    monkeypatch.setattr(statements, "_fiscal_year_ranges", fake_ranges)
    report = await statements.balance_sheet(
        None,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        periods=[
            statements.StatementPeriod(
                label="As of 2026-01-31", start_date=None, end_date=date(2026, 1, 31)
            )
        ],
    )
    assert report.total_assets == (Decimal("100.00"),)
    assert report.total_equity == (Decimal("90.00"),)
    assert report.difference == (Decimal("10.00"),)
    assert report.balanced == (False,)


async def _close_fiscal_year(
    app: Any, manager_app: Any, year: dict[str, Any], retained: dict[str, Any]
) -> None:
    """Close every period then the year through the API (test shorthand)."""
    periods = await api_request(
        app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    assert periods.status_code == 200, periods.text
    for period in sorted(periods.json()["items"], key=lambda row: row["start_date"]):
        if period["fiscal_year"] != year["id"]:
            continue
        closed = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{period['id']}/close"
        )
        assert closed.status_code == 200, closed.text
    closed_year = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert closed_year.status_code == 200, closed_year.text


async def test_closed_year_pnl_comparison_and_drilldown_match_the_open_year(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    chart = await _seed_chart(app, "CY")
    year25 = await create_doc(
        app, YEAR, {"year_name": "FY25", "start_date": "2025-01-01", "end_date": "2025-12-31"}
    )
    year26 = await create_doc(
        app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    for year in (year25, year26):
        generated = await api_request(
            manager_app,
            "POST",
            f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}",
        )
        assert generated.status_code == 200, generated.text
    await _post(
        app,
        [_line(chart["cash"], "300"), _line(chart["sales"], credit="300")],
        "2025-03-10",
    )
    await _post(
        app,
        [_line(chart["office"], "100"), _line(chart["cash"], credit="100")],
        "2025-04-10",
    )

    def _assert_open_year(body: dict[str, Any]) -> None:
        assert body["income_total"] == ["300.00"]
        assert body["expense_total"] == ["100.00"]
        assert body["net_profit"] == ["200.00"]

    before = await api_request(app, "GET", f"{STATEMENTS}/profit_loss?fiscal_year={year25['id']}")
    assert before.status_code == 200, before.text
    _assert_open_year(before.json())
    before_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['sales']['id']}"
        "&from_date=2025-01-01&to_date=2025-12-31&exclude_closing=true",
    )
    assert before_drill.status_code == 200, before_drill.text
    assert before_drill.json()["net"] == "-300.00"
    assert before_drill.json()["statement_amount"] == "300.00"

    await _close_fiscal_year(app, manager_app, year25, chart["retained"])

    after = await api_request(app, "GET", f"{STATEMENTS}/profit_loss?fiscal_year={year25['id']}")
    assert after.status_code == 200, after.text
    _assert_open_year(after.json())
    after_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['sales']['id']}"
        "&from_date=2025-01-01&to_date=2025-12-31&exclude_closing=true",
    )
    assert after_drill.status_code == 200, after_drill.text
    assert after_drill.json()["net"] == "-300.00"
    assert after_drill.json()["statement_amount"] == "300.00"
    raw_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['sales']['id']}"
        "&from_date=2025-01-01&to_date=2025-12-31",
    )
    assert raw_drill.json()["net"] == "0.00"

    # A range ending exactly on the closing date is not poisoned either.
    closing_day = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2025-01-01&to_date=2025-12-31",
    )
    assert closing_day.status_code == 200, closing_day.text
    _assert_open_year(closing_day.json())

    # The trial balance movement excludes the closing journal (operating
    # activity stays 300/100) while the closing balances include it.
    trial = await api_request(app, "GET", f"{STATEMENTS}/trial_balance?fiscal_year={year25['id']}")
    assert trial.status_code == 200, trial.text
    trial_body = trial.json()
    assert trial_body["total_period_debit"] == ["400.00"]
    assert trial_body["total_period_credit"] == ["400.00"]
    assert trial_body["total_closing_debit"] == ["200.00"]
    assert trial_body["total_closing_credit"] == ["200.00"]
    trial_rows = {row["account_code"]: row for row in trial_body["rows"]}
    assert trial_rows["CY-4100"]["period_debit"] == ["0.00"]
    assert trial_rows["CY-4100"]["period_credit"] == ["300.00"]
    assert trial_rows["CY-4100"]["period_net"] == ["-300.00"]
    assert trial_rows["CY-4100"]["closing_net"] == ["0.00"]
    assert trial_rows["CY-1100"]["period_debit"] == ["300.00"]
    assert trial_rows["CY-1100"]["period_credit"] == ["100.00"]
    assert trial_rows["CY-1100"]["closing_debit"] == ["200.00"]

    # A previous-year comparison of a closed year keeps its real result.
    await _post(
        app,
        [_line(chart["cash"], "50"), _line(chart["sales"], credit="50")],
        "2026-02-10",
    )
    compared = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?fiscal_year={year26['id']}&compare=previous_year",
    )
    assert compared.status_code == 200, compared.text
    compared_body = compared.json()
    assert [column["label"] for column in compared_body["columns"]] == [
        "2025-01-01 - 2025-12-31",
        "FY26",
    ]
    assert compared_body["income_total"] == ["300.00", "50.00"]
    assert compared_body["expense_total"] == ["100.00", "0.00"]
    assert compared_body["net_profit"] == ["200.00", "50.00"]

    reopened = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year25['id']}/reopen?cancel_closing_entry=true",
    )
    assert reopened.status_code == 200, reopened.text
    after_reopen = await api_request(
        app, "GET", f"{STATEMENTS}/profit_loss?fiscal_year={year25['id']}"
    )
    assert after_reopen.status_code == 200, after_reopen.text
    _assert_open_year(after_reopen.json())
    reopened_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['sales']['id']}"
        "&from_date=2025-01-01&to_date=2025-12-31&exclude_closing=true",
    )
    assert reopened_drill.status_code == 200, reopened_drill.text
    assert reopened_drill.json()["net"] == "-300.00"
    assert reopened_drill.json()["statement_amount"] == "300.00"


async def test_statement_currency_only_when_invoicing_is_enabled(
    accounting_tenants: dict[str, Any],
) -> None:
    """The base-currency label never comes from another tenant's service."""
    import asyncpg
    from test_accounting_helpers import ADMIN_DSN

    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "CUR")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    for path in (
        f"{STATEMENTS}/trial_balance?from_date=2026-01-01&to_date=2026-01-31",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
        f"{STATEMENTS}/balance_sheet?as_of=2026-01-31",
    ):
        response = await api_request(app, "GET", path)
        assert response.status_code == 200, response.text
        assert response.json()["currency"] is None, path

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        installed = await admin.fetchval(
            "SELECT 1 FROM meta.installed_module WHERE name = 'invoicing'"
        )
        if installed is None:
            return
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'invoicing', 'enabled') ON CONFLICT DO NOTHING",
            accounting_tenants["tenant_id"],
        )
        enabled = await api_request(
            app,
            "GET",
            f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["currency"] == "USD"
    finally:
        await admin.close()


async def test_service_reads_filter_by_tenant_without_rls(
    accounting_tenants: dict[str, Any],
) -> None:
    """The privileged-connection path (ctx.services callers) stays tenant-scoped."""
    import asyncpg
    from erp_accounting import statements as statement_reads
    from erp_core import errors as core_errors
    from test_accounting_helpers import ADMIN_DSN

    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    other_app = app_for(accounting_tenants["other"], ("Tenant Admin",))
    chart = await _seed_chart(app, "TNA")
    other_chart = await _seed_chart(other_app, "TNB")
    other_year = await create_doc(
        other_app,
        YEAR,
        {"year_name": "TNB-FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"},
    )
    generated = await api_request(
        other_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={other_year['id']}"
    )
    assert generated.status_code == 200, generated.text
    other_periods = await api_request(
        other_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    other_period = other_periods.json()["items"][0]
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    await _post(
        other_app,
        [_line(other_chart["cash"], "999"), _line(other_chart["sales"], credit="999")],
        "2026-01-10",
    )
    period = statement_reads.StatementPeriod(
        label="2026-01", start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
    )
    tenant_id = accounting_tenants["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        accounts = await statement_reads._load_accounts(admin, tenant_id=tenant_id)
        assert set(accounts) == {UUID(account["id"]) for account in chart.values()}

        profit = await statement_reads.profit_and_loss(admin, tenant_id=tenant_id, periods=[period])
        assert profit.income_total == (Decimal("100.00"),)
        assert all(not row.account_code.startswith("TNB-") for row in profit.rows)

        trial = await statement_reads.trial_balance(admin, tenant_id=tenant_id, periods=[period])
        assert trial.total_period_debit == (Decimal("100.00"),)
        assert all(not row.account_code.startswith("TNB-") for row in trial.rows)

        sheet = await statement_reads.balance_sheet(
            admin,
            tenant_id=tenant_id,
            periods=[
                statement_reads.StatementPeriod(
                    label="As of 2026-01-31", start_date=None, end_date=date(2026, 1, 31)
                )
            ],
        )
        assert sheet.total_assets == (Decimal("100.00"),)

        drill = await statement_reads.drill_down(
            admin, tenant_id=tenant_id, account_id=UUID(chart["cash"]["id"])
        )
        assert drill.total == 1
        assert drill.net == Decimal("100.00")
        with pytest.raises(core_errors.NotFound):
            await statement_reads.drill_down(
                admin, tenant_id=tenant_id, account_id=UUID(other_chart["cash"]["id"])
            )
        with pytest.raises(core_errors.NotFound):
            await statement_reads.resolve_periods(
                admin,
                tenant_id=tenant_id,
                kind="trial_balance",
                fiscal_year_id=UUID(other_year["id"]),
            )
        with pytest.raises(core_errors.NotFound):
            await statement_reads.resolve_periods(
                admin,
                tenant_id=tenant_id,
                kind="profit_loss",
                fiscal_period_id=UUID(other_period["id"]),
            )
    finally:
        await admin.close()


async def test_period_boundaries_and_opening_balance(
    accounting_tenants: dict[str, Any],
) -> None:
    """Start/end days are inside the period; the day before is opening."""
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "BND")
    await _post(
        app,
        [_line(chart["cash"], "10"), _line(chart["sales"], credit="10")],
        "2025-12-31",
    )
    await _post(
        app,
        [_line(chart["cash"], "20"), _line(chart["sales"], credit="20")],
        "2026-01-01",
    )
    await _post(
        app,
        [_line(chart["cash"], "30"), _line(chart["sales"], credit="30")],
        "2026-01-31",
    )
    trial = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert trial.status_code == 200, trial.text
    rows = {row["account_code"]: row for row in trial.json()["rows"]}
    cash = rows["BND-1100"]
    assert cash["opening_debit"] == ["10.00"]
    assert cash["opening_credit"] == ["0.00"]
    assert cash["period_debit"] == ["50.00"]
    assert cash["period_credit"] == ["0.00"]
    assert cash["closing_debit"] == ["60.00"]
    sales = rows["BND-4100"]
    assert sales["opening_credit"] == ["10.00"]
    assert sales["period_credit"] == ["50.00"]
    assert sales["closing_credit"] == ["60.00"]

    profit = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert profit.status_code == 200, profit.text
    assert profit.json()["income_total"] == ["50.00"]
    assert profit.json()["net_profit"] == ["50.00"]

    drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['cash']['id']}"
        "&from_date=2026-01-01&to_date=2026-01-31",
    )
    assert drill.status_code == 200, drill.text
    assert drill.json()["total"] == 2
    assert drill.json()["total_debit"] == "50.00"
    assert drill.json()["net"] == "50.00"
    only_start = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['cash']['id']}"
        "&from_date=2026-01-01&to_date=2026-01-01",
    )
    assert only_start.status_code == 200, only_start.text
    assert only_start.json()["total"] == 1
    assert only_start.json()["total_debit"] == "20.00"


async def test_comparison_percentage_edge_cases(
    accounting_tenants: dict[str, Any],
) -> None:
    """Zero base, negative base and half-up rounding are explicit."""
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "PCT")
    # January: a contra income line (-50) and a 160 base for the rounding case.
    await _post(
        app,
        [_line(chart["consulting"], "50"), _line(chart["cash"], credit="50")],
        "2026-01-10",
    )
    await _post(
        app,
        [_line(chart["cash"], "160"), _line(chart["sales"], credit="160")],
        "2026-01-11",
    )
    # February: Sales appears only now (zero base), consulting turns positive,
    # and Sales moves 160 -> 161 (0.625% -> half-up 0.63).
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-02-10",
    )
    await _post(
        app,
        [_line(chart["cash"], "50"), _line(chart["consulting"], credit="50")],
        "2026-02-11",
    )
    await _post(
        app,
        [_line(chart["cash"], "1"), _line(chart["sales"], credit="1")],
        "2026-02-12",
    )
    response = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?periods=2026-01-01:2026-01-31&periods=2026-02-01:2026-02-28",
    )
    assert response.status_code == 200, response.text
    rows = {row["account_code"]: row for row in response.json()["rows"]}
    # Sales moved 160 -> 101: absolute -59, percent -36.875 -> -36.88.
    assert rows["PCT-4100"]["amounts"] == ["160.00", "101.00"]
    assert rows["PCT-4100"]["changes"] == [
        None,
        {"absolute": "-59.00", "percent": "-36.88"},
    ]
    # Consulting moved -50 -> 50: absolute 100, percent 200 (abs base).
    assert rows["PCT-4200"]["amounts"] == ["-50.00", "50.00"]
    assert rows["PCT-4200"]["changes"] == [
        None,
        {"absolute": "100.00", "percent": "200.00"},
    ]

    # A dedicated 0 -> 100 row proves percent is null (not 0.00).
    zero_chart = await _seed_chart(app, "ZPC")
    await _post(
        app,
        [_line(zero_chart["cash"], "100"), _line(zero_chart["sales"], credit="100")],
        "2026-02-10",
    )
    zero = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?periods=2026-01-01:2026-01-31&periods=2026-02-01:2026-02-28",
    )
    assert zero.status_code == 200, zero.text
    zero_rows = {row["account_code"]: row for row in zero.json()["rows"]}
    assert zero_rows["ZPC-4100"]["amounts"] == ["0.00", "100.00"]
    assert zero_rows["ZPC-4100"]["changes"] == [
        None,
        {"absolute": "100.00", "percent": None},
    ]

    # Rounding: 1/160 = 0.625% rounds half-up to 0.63, not half-even 0.62.
    fresh = await create_doc(
        app,
        ACCOUNT,
        {"account_code": "PCT-4300", "account_name": "Rounding", "root_type": "Income"},
    )
    await _post(
        app,
        [_line(chart["cash"], "160"), _line(fresh, credit="160")],
        "2026-03-10",
    )
    await _post(
        app,
        [_line(chart["cash"], "161"), _line(fresh, credit="161")],
        "2026-04-10",
    )
    rounding_only = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?periods=2026-03-01:2026-03-31&periods=2026-04-01:2026-04-30",
    )
    assert rounding_only.status_code == 200, rounding_only.text
    rounding_row = next(
        row for row in rounding_only.json()["rows"] if row["account_code"] == "PCT-4300"
    )
    assert rounding_row["amounts"] == ["160.00", "161.00"]
    assert rounding_row["changes"] == [None, {"absolute": "1.00", "percent": "0.63"}]


async def test_csv_neutralizes_formulas_and_keeps_exact_numbers(
    accounting_tenants: dict[str, Any],
) -> None:
    """CSV cells are formula-safe; TB opening/closing and BS difference are exact."""
    import csv
    import io

    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "CSV")
    dangerous_name = '=HYPERLINK("http://example.test"), "quoted"\nnext line'
    dangerous = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": "CSV-1300",
            "account_name": dangerous_name,
            "root_type": "Asset",
            "parent_account": chart["assets"]["id"],
        },
    )
    await _post(
        app,
        [_line(dangerous, "10"), _line(chart["sales"], credit="10")],
        "2025-12-31",
    )
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    trial = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/trial_balance/export?from_date=2026-01-01&to_date=2026-01-31",
    )
    assert trial.status_code == 200, trial.text
    rows = list(csv.reader(io.StringIO(trial.text)))
    assert rows[0][0:3] == ["Code", "Account", "Root type"]
    assert rows[0][3] == "2026-01-01 - 2026-01-31 opening debit"
    dangerous_row = next(row for row in rows if row[0] == "CSV-1300")
    assert dangerous_row[1] == f"'{dangerous_name}"
    assert dangerous_row[3:9] == ["10.00", "0.00", "0.00", "0.00", "10.00", "0.00"]
    cash_row = next(row for row in rows if row[0] == "CSV-1100")
    assert cash_row[3:9] == ["0.00", "0.00", "100.00", "0.00", "100.00", "0.00"]
    totals = rows[-1]
    assert totals[1] == "Total"
    assert totals[3:9] == ["10.00", "10.00", "100.00", "100.00", "110.00", "110.00"]

    sheet = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet/export?as_of=2026-01-31")
    assert sheet.status_code == 200, sheet.text
    sheet_rows = list(csv.reader(io.StringIO(sheet.text)))
    assert ["", "Difference", "Check", "0.00"] in sheet_rows
    assert ["", "Total assets", "Asset", "110.00"] in sheet_rows


async def test_comparison_extreme_and_calendar_dates(
    accounting_tenants: dict[str, Any],
) -> None:
    """Year-1 underflow is a 400; leap and month-end comparisons clamp."""
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    underflow = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=0001-01-01&to_date=0001-01-01&compare=previous_period",
    )
    assert underflow.status_code == 400, underflow.text
    assert underflow.json()["errors"][0]["field"] == "compare"
    for compare in ("previous_year", "previous_period"):
        underflow_sheet = await api_request(
            app,
            "GET",
            f"{STATEMENTS}/balance_sheet?as_of=0001-01-01&compare={compare}",
        )
        assert underflow_sheet.status_code == 400, underflow_sheet.text
        assert underflow_sheet.json()["errors"][0]["field"] == "compare"

    leap = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/balance_sheet?as_of=2024-02-29&compare=previous_year",
    )
    assert leap.status_code == 200, leap.text
    assert [column["label"] for column in leap.json()["columns"]] == [
        "As of 2023-02-28",
        "As of 2024-02-29",
    ]
    month_end = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/balance_sheet?as_of=2026-03-15&compare=previous_period",
    )
    assert month_end.status_code == 200, month_end.text
    assert [column["label"] for column in month_end.json()["columns"]] == [
        "As of 2026-02-28",
        "As of 2026-03-15",
    ]
    non_month = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?from_date=2026-02-10&to_date=2026-02-20&compare=previous_period",
    )
    assert non_month.status_code == 200, non_month.text
    assert [column["label"] for column in non_month.json()["columns"]] == [
        "2026-01-30 - 2026-02-09",
        "2026-02-10 - 2026-02-20",
    ]


async def test_balance_sheet_splits_current_and_prior_unclosed_earnings(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    chart = await _seed_chart(app, "PRIOR")
    year25 = await create_doc(
        app, YEAR, {"year_name": "FY25", "start_date": "2025-01-01", "end_date": "2025-12-31"}
    )
    year26 = await create_doc(
        app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    for year in (year25, year26):
        generated = await api_request(
            manager_app,
            "POST",
            f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}",
        )
        assert generated.status_code == 200, generated.text
    await _post(
        app,
        [_line(chart["cash"], "300"), _line(chart["sales"], credit="300")],
        "2025-03-10",
    )
    await _post(
        app,
        [_line(chart["office"], "100"), _line(chart["cash"], credit="100")],
        "2025-04-10",
    )
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-02-10",
    )
    sheet = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-06-30")
    assert sheet.status_code == 200, sheet.text
    body = sheet.json()
    assert body["current_earnings"] == ["100.00"]
    assert body["prior_unclosed_earnings"] == ["200.00"]
    assert body["total_equity"] == ["300.00"]
    assert body["total_assets"] == ["300.00"]
    assert body["balanced"] is True
    synthetic = {
        row["synthetic"]: row["amounts"] for row in body["rows"] if row["synthetic"] is not None
    }
    assert synthetic == {
        "current_earnings": ["100.00"],
        "prior_unclosed_earnings": ["200.00"],
    }

    await _close_fiscal_year(app, manager_app, year25, chart["retained"])
    closed = await api_request(app, "GET", f"{STATEMENTS}/balance_sheet?as_of=2026-06-30")
    assert closed.status_code == 200, closed.text
    closed_body = closed.json()
    assert closed_body["current_earnings"] == ["100.00"]
    assert closed_body["prior_unclosed_earnings"] == ["0.00"]
    assert closed_body["total_equity"] == ["300.00"]
    assert closed_body["total_assets"] == ["300.00"]
    assert closed_body["balanced"] is True
    closed_synthetic = {
        row["synthetic"]: row["amounts"]
        for row in closed_body["rows"]
        if row["synthetic"] is not None
    }
    assert closed_synthetic == {"current_earnings": ["100.00"]}


async def test_statement_validation_and_default_selection(
    accounting_tenants: dict[str, Any],
) -> None:
    from erp_accounting import statements as statement_reads
    from erp_core import errors as core_errors

    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    chart = await _seed_chart(app, "VAL")
    await _post(
        app,
        [_line(chart["cash"], "100"), _line(chart["sales"], credit="100")],
        "2026-01-10",
    )
    bad_drill = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/drilldown?account={chart['cash']['id']}"
        "&from_date=2026-02-01&to_date=2026-01-01",
    )
    assert bad_drill.status_code == 400, bad_drill.text
    assert bad_drill.json()["errors"][0]["field"] == "from_date"
    as_of_pnl = await api_request(app, "GET", f"{STATEMENTS}/profit_loss?as_of=2026-01-31")
    assert as_of_pnl.status_code == 400, as_of_pnl.text
    assert as_of_pnl.json()["errors"][0]["field"] == "as_of"
    custom_compare = await api_request(
        app,
        "GET",
        f"{STATEMENTS}/profit_loss?periods=2026-01-01:2026-01-31&compare=previous_year",
    )
    assert custom_compare.status_code == 400, custom_compare.text
    assert custom_compare.json()["errors"][0]["field"] == "periods"
    bad_limit = await api_request(
        app, "GET", f"{STATEMENTS}/drilldown?account={chart['cash']['id']}&limit=0"
    )
    assert bad_limit.status_code == 422, bad_limit.text
    bad_offset = await api_request(
        app, "GET", f"{STATEMENTS}/drilldown?account={chart['cash']['id']}&offset=-1"
    )
    assert bad_offset.status_code == 422, bad_offset.text

    as_of_trial = await api_request(app, "GET", f"{STATEMENTS}/trial_balance?as_of=2026-01-31")
    assert as_of_trial.status_code == 200, as_of_trial.text
    assert as_of_trial.json()["columns"] == [
        {
            "label": "As of 2026-01-31",
            "label_code": "range",
            "label_args": {"from": "1900-01-01", "to": "2026-01-31"},
            "start_date": "1900-01-01",
            "end_date": "2026-01-31",
        }
    ]
    assert as_of_trial.json()["total_period_debit"] == ["100.00"]

    for path, field in (
        (f"{STATEMENTS}/trial_balance", "columns"),
        (f"{STATEMENTS}/profit_loss", "columns"),
        (f"{STATEMENTS}/balance_sheet", "columns"),
    ):
        default = await api_request(app, "GET", path)
        assert default.status_code == 200, (path, default.text)
        assert len(default.json()[field]) == 1

    with pytest.raises(core_errors.ValidationError):
        statement_reads.normalize_periods(
            [{"label": "bad", "start_date": "2026-02-01", "end_date": "2026-01-01"}]
        )
    with pytest.raises(core_errors.ValidationError):
        await statement_reads.drill_down(
            None,  # type: ignore[arg-type]
            tenant_id=accounting_tenants["tenant_id"],
            account_id=UUID(chart["cash"]["id"]),
            limit=0,
        )
    with pytest.raises(core_errors.ValidationError):
        await statement_reads.drill_down(
            None,  # type: ignore[arg-type]
            tenant_id=accounting_tenants["tenant_id"],
            account_id=UUID(chart["cash"]["id"]),
            offset=-1,
        )
    with pytest.raises(core_errors.ValidationError):
        await statement_reads.drill_down(
            None,  # type: ignore[arg-type]
            tenant_id=accounting_tenants["tenant_id"],
            account_id=UUID(chart["cash"]["id"]),
            from_date=date(2026, 2, 1),
            to_date=date(2026, 1, 1),
        )


def test_csv_safe_neutralizes_every_formula_prefix_but_keeps_numbers() -> None:
    from erp_accounting.api import _csv_safe

    for prefix in ("=", "+", "-", "@"):
        assert _csv_safe(f"{prefix}cmd") == f"'{prefix}cmd"
        assert _csv_safe(f"{prefix}HYPERLINK(...)") == f"'{prefix}HYPERLINK(...)"
    assert _csv_safe("-10.00") == "-10.00"
    assert _csv_safe("+10.00") == "'+10.00"
    assert _csv_safe("plain") == "plain"
