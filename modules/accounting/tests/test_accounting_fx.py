"""Masterdata currency-path tests (issue #59 review, tests item 6).

With masterdata enabled, transaction amounts validate against their
currency's own places (JPY 0, KWD 3, USD 2): a 1000 JPY leg at 0.0067
posts against a 6.70 base leg, and a 3-place KWD leg balances against
2-place counter-legs. Unknown codes are refused; the suite also covers
`_currency_places` and the code check directly.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from test_accounting_helpers import ADMIN_DSN, api_request, app_for, submit_entry
from erp_accounting.rules import currency_places

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def _submit(app: Any, entry: dict[str, Any]) -> Any:
    return await submit_entry(app, ENTRY, entry)


async def test_jpy_and_kwd_legs_post_against_base_scale(
    fx_tenant: dict[str, Any],
) -> None:
    app = app_for(fx_tenant["users"]["admin"], ("Tenant Admin",))
    jpy_cash = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "J-1010",
            "account_name": "Yen cash",
            "root_type": "Asset",
            "currency": "JPY",
        },
    )
    income = await _create(
        app, ACCOUNT, {"account_code": "J-4000", "account_name": "Sales", "root_type": "Income"}
    )
    entry = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": jpy_cash["id"],
                    "debit": "6.70",
                    "credit": "0",
                    "transaction_currency": "JPY",
                    "transaction_amount": "1000",
                    "exchange_rate": "0.0067",
                },
                {"account": income["id"], "debit": "0", "credit": "6.70"},
            ],
        },
    )
    submit = await _submit(app, entry)
    assert submit.status_code == 200, submit.text

    kwd_cash = await _create(
        app,
        ACCOUNT,
        {
            "account_code": "J-1020",
            "account_name": "Dinar cash",
            "root_type": "Asset",
            "currency": "KWD",
        },
    )
    entry2 = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": kwd_cash["id"],
                    "debit": "3.06",
                    "credit": "0",
                    "transaction_currency": "KWD",
                    "transaction_amount": "1.234",
                    "exchange_rate": "2.48",
                },
                {"account": income["id"], "debit": "0", "credit": "3.06"},
            ],
        },
    )
    submit2 = await _submit(app, entry2)
    assert submit2.status_code == 200, submit2.text

    # Unknown codes are refused once the feature is on.
    entry3 = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": income["id"],
                    "debit": "10",
                    "credit": "0",
                    "transaction_currency": "XXQ",
                    "transaction_amount": "10",
                    "exchange_rate": "1",
                },
                {"account": jpy_cash["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    submit3 = await _submit(app, entry3)
    assert submit3.status_code == 400, submit3.text


async def test_currency_places_lookup(fx_tenant: dict[str, Any]) -> None:
    tenant_id = fx_tenant["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert (await currency_places(admin, tenant_id=tenant_id, code="JPY")) == 0
        assert (await currency_places(admin, tenant_id=tenant_id, code="KWD")) == 3
        assert (await currency_places(admin, tenant_id=tenant_id, code="XXQ")) is None
    finally:
        await admin.close()
