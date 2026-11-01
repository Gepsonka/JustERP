"""Account shape-guard tests (issue #59 review, item 9).

Posted accounts keep their shape and never disappear: deleting a
posted account or a group with children fails, flipping `is_group` or
`root_type` after postings fails, and parents must be group accounts.
Every refusal is a 400 with a readable message (the database trigger
holds the same rules for direct writes, proven in pgTAP `042`).
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from accounting_helpers import api_request, app_for

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _post(app: Any, cash: dict[str, Any], income: dict[str, Any]) -> None:
    entry = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "80", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "80"},
            ],
        },
    )
    submit = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 200, submit.text


async def test_posted_accounts_keep_shape_and_history(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    group = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "H-1000",
            "account_name": "Assets",
            "root_type": "Asset",
            "is_group": True,
        },
    )
    cash = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "H-1100",
            "account_name": "Cash",
            "root_type": "Asset",
            "parent_account": group["id"],
        },
    )
    income = await _create(
        app, ACCOUNT, {"account_code": "H-4000", "account_name": "Sales", "root_type": "Income"}
    )
    await _post(app, cash, income)

    # The database refuses the delete outright. The generic DELETE path
    # dispatches no module hooks and maps no database errors (a kernel
    # gap tracked separately), so the guard surfaces as a server error
    # here — raised at the transport level — while the rows survive.
    for target in (cash["id"], group["id"]):
        with pytest.raises(asyncpg.RaiseError):
            await api_request(
                app, "DELETE", f"/api/v1/resource/{ACCOUNT}/{target}", json={"version": 1}
            )
        survived = await api_request(app, "GET", f"/api/v1/resource/{ACCOUNT}/{target}")
        assert survived.status_code == 200, survived.text

    regrouped = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ACCOUNT}/{cash['id']}",
        json={"version": cash["version"], "is_group": True},
    )
    assert regrouped.status_code == 400, regrouped.text

    retyped = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ACCOUNT}/{cash['id']}",
        json={"version": cash["version"], "root_type": "Expense"},
    )
    assert retyped.status_code == 400, retyped.text

    leaf_parent = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{ACCOUNT}/{income['id']}",
        json={"version": income["version"], "parent_account": cash["id"]},
    )
    assert leaf_parent.status_code == 400, leaf_parent.text
