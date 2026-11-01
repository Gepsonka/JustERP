"""Precision and serialization tests (issue #59 review, item 11).

Money travels as plain fixed-point strings: the API never emits
exponent notation, and amounts beyond their currency's decimal places
or the sane magnitude bound are refused naming the field.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from accounting_helpers import api_request, app_for
from erp_accounting.api import _fmt

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


def test_fixed_point_serialization() -> None:
    assert _fmt(Decimal("1E+5")) == "100000"
    assert _fmt(Decimal("100.00")) == "100.00"
    assert _fmt(Decimal("0.0001")) == "0.0001"
    assert _fmt(Decimal(0)) == "0"


async def test_trial_balance_emits_plain_strings(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ACCOUNT}",
        json={"account_code": "X-1000", "account_name": "Cash", "root_type": "Asset"},
    )
    assert cash.status_code == 201, cash.text
    income = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ACCOUNT}",
        json={"account_code": "X-4000", "account_name": "Sales", "root_type": "Income"},
    )
    assert income.status_code == 201, income.text
    entry = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{ENTRY}",
        json={
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash.json()["id"], "debit": "1500.50", "credit": "0"},
                {"account": income.json()["id"], "debit": "0", "credit": "1500.50"},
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

    trial = await api_request(app, "GET", "/api/v1/accounting/trial_balance")
    assert trial.status_code == 200, trial.text
    body = trial.json()
    assert body["total_debit"] == "1500.50"
    assert body["total_credit"] == "1500.50"
    for row in body["rows"]:
        for key in ("debit", "credit"):
            assert "e" not in row[key].lower(), row
