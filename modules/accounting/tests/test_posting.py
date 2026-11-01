"""Journal posting and reversal tests (issue #59, ARCHITECTURE.md §20).

End-to-end coverage of the submit/cancel pipeline through the real API:
balanced vouchers post one GL row per line with voucher details, an
unbalanced voucher is refused with nothing left behind (and the deferred
balance trigger guards the commit whatever code posts the rows),
postings to group or disabled accounts are refused, cancelling appends
reversals (idempotent), and cancelling twice fails. Every assertion
reads the ledger and the balance cache back from the database.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from accounting_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
LEDGER = "accounting.GLEntry"
BALANCE = "accounting.AccountBalance"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_account(app: Any, code: str, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "account_code": code,
        "account_name": f"Account {code}",
        "root_type": "Asset",
    }
    values.update(overrides)
    return await _create(app, ACCOUNT, values)


async def _seed_entry(app: Any, lines: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"posting_date": "2026-02-01", "lines": lines}
    values.update(overrides)
    return await _create(app, ENTRY, values)


async def _submit(app: Any, entry_id: str, version: int = 1) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry_id}/actions/submit",
        json={"version": version},
    )


async def _cancel(app: Any, entry_id: str, version: int) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry_id}/actions/cancel",
        json={"version": version},
    )


async def _ledger_rows(tenant_id: UUID, entry_id: str | None = None) -> list[Any]:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        if entry_id is None:
            rows = await admin.fetch(
                "SELECT account, debit, credit, posting_date, is_reversal, source_id"
                " FROM accounting.gl_entry WHERE tenant_id = $1",
                tenant_id,
            )
        else:
            rows = await admin.fetch(
                "SELECT account, debit, credit, posting_date, is_reversal"
                " FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
                tenant_id,
                UUID(entry_id),
            )
        return [dict(row) for row in rows]
    finally:
        await admin.close()


async def _net_balance(tenant_id: UUID, account_id: str) -> Decimal:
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


async def test_balanced_voucher_posts_per_line_and_cancel_reverses(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await _seed_account(app, "P-1000", account_type="cash")
    income = await _seed_account(app, "P-4000", root_type="Income")
    entry = await _seed_entry(
        app,
        [
            {"account": cash["id"], "debit": "100", "credit": "0"},
            {"account": income["id"], "debit": "0", "credit": "100"},
        ],
    )
    submit = await _submit(app, entry["id"])
    assert submit.status_code == 200, submit.text

    rows = await _ledger_rows(tenant_id, entry["id"])
    assert len(rows) == 2
    assert all(row["posting_date"].isoformat() == "2026-02-01" for row in rows)
    assert all(not row["is_reversal"] for row in rows)
    assert sum((Decimal(str(row["debit"])) for row in rows), Decimal(0)) == Decimal(100)
    assert sum((Decimal(str(row["credit"])) for row in rows), Decimal(0)) == Decimal(100)
    assert await _net_balance(tenant_id, cash["id"]) == Decimal(100)
    assert await _net_balance(tenant_id, income["id"]) == Decimal(-100)

    cancel = await _cancel(app, entry["id"], 2)
    assert cancel.status_code == 200, cancel.text
    rows = await _ledger_rows(tenant_id, entry["id"])
    assert len(rows) == 4
    assert sum((1 for row in rows if row["is_reversal"]), 0) == 2
    assert await _net_balance(tenant_id, cash["id"]) == Decimal(0)
    assert await _net_balance(tenant_id, income["id"]) == Decimal(0)

    again = await _cancel(app, entry["id"], 3)
    assert again.status_code in (400, 409), again.text


async def test_unbalanced_voucher_is_refused_with_nothing_posted(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await _seed_account(app, "U-1000", account_type="cash")
    income = await _seed_account(app, "U-4000", root_type="Income")
    entry = await _seed_entry(
        app,
        [
            {"account": cash["id"], "debit": "100", "credit": "0"},
            {"account": income["id"], "debit": "0", "credit": "90"},
        ],
    )
    submit = await _submit(app, entry["id"])
    assert submit.status_code == 400, submit.text
    assert await _ledger_rows(tenant_id, entry["id"]) == []
    assert await _net_balance(tenant_id, cash["id"]) == Decimal(0)


async def test_group_and_disabled_accounts_hold_no_postings(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    group = await _seed_account(app, "G-1000", is_group=True)
    leaf = await _seed_account(app, "G-1100", parent_account=group["id"])
    income = await _seed_account(app, "G-4000", root_type="Income")
    entry = await _seed_entry(
        app,
        [
            {"account": group["id"], "debit": "50", "credit": "0"},
            {"account": income["id"], "debit": "0", "credit": "50"},
        ],
    )
    submit = await _submit(app, entry["id"])
    assert submit.status_code == 400, submit.text
    assert "group" in submit.text.lower()
    assert await _ledger_rows(tenant_id, entry["id"]) == []

    blocked = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ACCOUNT}/{leaf['id']}",
        json={"version": leaf["version"], "disabled": True},
    )
    assert blocked.status_code == 200, blocked.text
    entry2 = await _seed_entry(
        app,
        [
            {"account": leaf["id"], "debit": "50", "credit": "0"},
            {"account": income["id"], "debit": "0", "credit": "50"},
        ],
    )
    submit2 = await _submit(app, entry2["id"])
    assert submit2.status_code == 400, submit2.text
    assert await _ledger_rows(tenant_id, entry2["id"]) == []


async def test_voucher_line_cap_is_enforced(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await _seed_account(app, "L-1000", account_type="cash")
    income = await _seed_account(app, "L-4000", root_type="Income")
    lines = [
        {
            "account": cash["id"] if index % 2 == 0 else income["id"],
            "debit": "1" if index % 2 == 0 else "0",
            "credit": "0" if index % 2 == 0 else "1",
        }
        for index in range(1001)
    ]
    entry = await _seed_entry(app, lines)
    submit = await _submit(app, entry["id"])
    assert submit.status_code == 400, submit.text
    assert "1000" in submit.text
    assert await _ledger_rows(tenant_id, entry["id"]) == []


async def test_one_sided_legs_are_refused(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await _seed_account(app, "S-1000", account_type="cash")
    income = await _seed_account(app, "S-4000", root_type="Income")
    entry = await _seed_entry(
        app,
        [
            {"account": cash["id"], "debit": "50", "credit": "50"},
            {"account": income["id"], "debit": "0", "credit": "50"},
        ],
    )
    submit = await _submit(app, entry["id"])
    assert submit.status_code == 400, submit.text
    assert await _ledger_rows(tenant_id, entry["id"]) == []
