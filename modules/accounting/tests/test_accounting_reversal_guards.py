"""Reversal guard tests (issue #59 review, items 2 and 10).

Reversals land in the voucher's own period, so cancelling a voucher of
a closed period (or closed year) is refused with a clear error telling
the user to reopen it first — the database guard holds the same rule.
Disabling an account never strands history: posted vouchers stay
reversible, and the refusal surfaces as a 400, never a raw 500.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from test_accounting_helpers import (
    ADMIN_DSN,
    api_request,
    app_for,
    cancel_entry,
    create_doc,
    submit_entry,
)

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"
PERIOD = "accounting.FiscalPeriod"


async def _net(tenant_id: UUID, account_id: str) -> Decimal:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT debit, credit FROM accounting.gl_entry_balance"
            " WHERE tenant_id = $1 AND account = $2",
            tenant_id,
            UUID(account_id),
        )
        if row is None:
            return Decimal(0)
        return Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
    finally:
        await admin.close()


async def test_cancel_into_closed_period_is_refused(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await create_doc(
        admin_app, ACCOUNT, {"account_code": "V-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "V-4000", "account_name": "Sales", "root_type": "Income"},
    )
    year = await create_doc(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    generated = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert generated.status_code == 200, generated.text
    entry = await create_doc(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "100", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "100"},
            ],
        },
    )
    submit = await submit_entry(admin_app, ENTRY, entry)
    assert submit.status_code == 200, submit.text

    periods = await api_request(
        admin_app, "GET", "/api/v1/resource/accounting.FiscalPeriod?limit=100&order_by=start_date"
    )
    jan_feb = sorted(periods.json()["items"], key=lambda row: row["start_date"])[:2]
    for row in jan_feb:
        closed = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{row['id']}/close"
        )
        assert closed.status_code == 200, closed.text

    cancel = await cancel_entry(manager_app, ENTRY, submit.json())
    assert cancel.status_code == 400, cancel.text
    assert "reopen" in cancel.text.lower()
    assert await _net(tenant_id, cash["id"]) == Decimal(100)

    reopened = await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/{jan_feb[1]['id']}/reopen"
    )
    assert reopened.status_code == 200, reopened.text
    cancel2 = await cancel_entry(manager_app, ENTRY, submit.json())
    assert cancel2.status_code == 200, cancel2.text
    assert await _net(tenant_id, cash["id"]) == Decimal(0)

    fresh = await create_doc(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "20", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "20"},
            ],
        },
    )
    resubmit = await submit_entry(admin_app, ENTRY, fresh)
    assert resubmit.status_code == 200, resubmit.text
    assert await _net(tenant_id, cash["id"]) == Decimal(20)


async def test_cancel_closing_journal_needs_reopen_first(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    cash = await create_doc(
        admin_app, ACCOUNT, {"account_code": "W-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "W-4000", "account_name": "Sales", "root_type": "Income"},
    )
    retained = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "W-3200", "account_name": "Retained", "root_type": "Equity"},
    )
    entry = await create_doc(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "50", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "50"},
            ],
        },
    )
    submit = await submit_entry(admin_app, ENTRY, entry)
    assert submit.status_code == 200, submit.text
    year = await create_doc(
        admin_app, YEAR, {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"}
    )
    await api_request(
        manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    periods = await api_request(
        admin_app, "GET", f"/api/v1/resource/{PERIOD}?limit=100&order_by=start_date"
    )
    for row in sorted(periods.json()["items"], key=lambda item: item["start_date"]):
        done = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{row['id']}/close"
        )
        assert done.status_code == 200, done.text
    shut = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/close?retained_earnings_account={retained['id']}",
    )
    assert shut.status_code == 200, shut.text
    closing_id = shut.json()["closing_entry"]
    assert closing_id is not None

    closing = await api_request(admin_app, "GET", f"/api/v1/resource/{ENTRY}/{closing_id}")
    assert closing.status_code == 200, closing.text
    cancel = await api_request(
        manager_app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{closing_id}/actions/cancel",
        json={"version": closing.json()["version"]},
    )
    assert cancel.status_code == 400, cancel.text
    assert "reopen" in cancel.text.lower()

    reopened = await api_request(
        manager_app,
        "POST",
        f"/api/v1/accounting/years/{year['id']}/reopen?cancel_closing_entry=true",
    )
    assert reopened.status_code == 200, reopened.text
    closing = await api_request(admin_app, "GET", f"/api/v1/resource/{ENTRY}/{closing_id}")
    assert closing.status_code == 200, closing.text
    assert closing.json()["docstatus"] == 2


async def test_cancel_after_disabling_an_account_still_reverses(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await create_doc(
        admin_app, ACCOUNT, {"account_code": "D-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "D-4000", "account_name": "Sales", "root_type": "Income"},
    )
    entry = await create_doc(
        admin_app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "50", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "50"},
            ],
        },
    )
    submit = await submit_entry(admin_app, ENTRY, entry)
    assert submit.status_code == 200, submit.text

    patched = await api_request(
        admin_app,
        "PATCH",
        f"/api/v1/resource/{ACCOUNT}/{cash['id']}",
        json={"version": cash["version"], "disabled": True},
    )
    assert patched.status_code == 200, patched.text

    cancel = await cancel_entry(admin_app, ENTRY, submit.json())
    assert cancel.status_code == 200, cancel.text
    assert await _net(tenant_id, cash["id"]) == Decimal(0)
    assert await _net(tenant_id, income["id"]) == Decimal(0)
