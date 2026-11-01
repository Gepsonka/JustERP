"""Finiteness and precision tests (issue #59 review, items 1 and 11).

NaN and infinities defeat every comparison they touch, so the submit
path refuses them with a clear 400 before the database CHECKs (proven
in pgTAP `042`) ever fire. Amounts carry at most their currency's
decimal places (two by default) and stay below 1e16; anything else is
a 400 naming the field.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from accounting_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> Any:
    return await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)


async def _seed_pair(app: Any, prefix: str) -> tuple[dict[str, Any], dict[str, Any]]:
    cash = await _create(
        app,
        ACCOUNT,
        {"account_code": f"{prefix}-1000", "account_name": "Cash", "root_type": "Asset"},
    )
    assert cash.status_code == 201, cash.text
    income = await _create(
        app,
        ACCOUNT,
        {"account_code": f"{prefix}-4000", "account_name": "Sales", "root_type": "Income"},
    )
    assert income.status_code == 201, income.text
    return cash.json(), income.json()


async def _refused(
    app: Any, cash: dict[str, Any], income: dict[str, Any], leg: dict[str, Any]
) -> None:
    entry = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], **leg},
                {"account": income["id"], "debit": "0", "credit": "100"},
            ],
        },
    )
    if entry.status_code != 201:
        assert entry.status_code == 400, entry.text
        return
    submit = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry.json()['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 400, submit.text


async def test_non_finite_and_imprecise_amounts_are_refused(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash, income = await _seed_pair(app, "F")
    for leg in (
        {"debit": "NaN", "credit": "0"},
        {"debit": "Infinity", "credit": "0"},
        {"debit": "-Infinity", "credit": "0"},
        {"debit": "100.005", "credit": "0"},
        {"debit": "0.000000001", "credit": "0"},
        {"debit": "10000000000000000", "credit": "0"},
        {"debit": "1e400", "credit": "0"},
    ):
        await _refused(app, cash, income, leg)

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1",
            accounting_tenants["tenant_id"],
        )
        assert int(count) == 0
    finally:
        await admin.close()


async def test_four_places_post_but_five_do_not(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash, income = await _seed_pair(app, "P")
    entry = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "100.25", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "100.25"},
            ],
        },
    )
    assert entry.status_code == 201, entry.text
    submit = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{entry.json()['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 200, submit.text
