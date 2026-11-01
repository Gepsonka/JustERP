"""Multi-currency leg tests (issue #59 review, item 14).

A line carrying a transaction currency, amount and rate must convert
to its base leg within one smallest unit, and the transaction currency
must match the account's currency when the account names one. The
database guard holds the same rule for direct writes (proven in pgTAP
`042`); the per-currency balance rule is documented in
`apps/docs/public/authoring/accounting.md`.
"""

from __future__ import annotations

from typing import Any

import pytest
from accounting_helpers import api_request, app_for

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def test_consistent_conversion_posts_and_mismatches_refuse(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash = await _create(
        app, ACCOUNT, {"account_code": "M-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    eur_cash = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "M-1010",
            "account_name": "Euro cash",
            "root_type": "Asset",
            "currency": "EUR",
        },
    )
    income = await _create(
        app, ACCOUNT, {"account_code": "M-4000", "account_name": "Sales", "root_type": "Income"}
    )

    good = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": eur_cash["id"],
                    "debit": "900",
                    "credit": "0",
                    "transaction_currency": "EUR",
                    "transaction_amount": "1000",
                    "exchange_rate": "0.9",
                },
                {"account": income["id"], "debit": "0", "credit": "900"},
            ],
        },
    )
    submit = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{good['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit.status_code == 200, submit.text

    # 1000 EUR @ 0.9 converts to 900, not 100: refused.
    bad_rate = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": cash["id"],
                    "debit": "100",
                    "credit": "0",
                    "transaction_currency": "EUR",
                    "transaction_amount": "1000",
                    "exchange_rate": "0.9",
                },
                {"account": income["id"], "debit": "0", "credit": "100"},
            ],
        },
    )
    submit_bad = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{bad_rate['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit_bad.status_code == 400, submit_bad.text

    # EUR leg against a USD account: refused.
    usd_cash = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "M-1020",
            "account_name": "Dollar cash",
            "root_type": "Asset",
            "currency": "USD",
        },
    )
    wrong_account = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": usd_cash["id"],
                    "debit": "900",
                    "credit": "0",
                    "transaction_currency": "EUR",
                    "transaction_amount": "1000",
                    "exchange_rate": "0.9",
                },
                {"account": income["id"], "debit": "0", "credit": "900"},
            ],
        },
    )
    submit_wrong = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}/{wrong_account['id']}/actions/submit",
        json={"version": 1},
    )
    assert submit_wrong.status_code == 400, submit_wrong.text
