"""Cross-tenant isolation tests (issue #59 review, tests item 3).

The `other` tenant's real ids are used from the bookkeeping tenant:
reads are 404, writes naming foreign masters are 400, and closing
actions on foreign years/periods are 404 — never a leak, never a
cross-tenant write.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_accounting_helpers import api_request, app_for

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"
YEAR = "accounting.FiscalYear"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def test_other_tenant_ids_stay_isolated(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    other_app = app_for(accounting_tenants["other"], ("Tenant Admin",))
    foreign_account = await _create(
        other_app,
        ACCOUNT,
        {"account_code": "X-1000", "account_name": "Foreign", "root_type": "Asset"},
    )
    own_cash = await _create(
        admin_app, ACCOUNT, {"account_code": "X-1100", "account_name": "Cash", "root_type": "Asset"}
    )
    foreign_year = await _create(
        other_app,
        YEAR,
        {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"},
    )

    read = await api_request(
        admin_app, "GET", f"/api/v1/resource/{ACCOUNT}/{foreign_account['id']}"
    )
    assert read.status_code == 404, read.text

    # A line naming a foreign account is refused at create: the link
    # points at a document this tenant cannot read.
    entry = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/{ENTRY}",
        json={
            "posting_date": "2026-02-01",
            "lines": [
                {"account": foreign_account["id"], "debit": "10", "credit": "0"},
                {"account": own_cash["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    assert entry.status_code == 400, entry.text

    balance = await api_request(
        admin_app, "GET", f"/api/v1/accounting/balance?account={foreign_account['id']}"
    )
    assert balance.status_code == 404, balance.text

    generate = await api_request(
        admin_app,
        "POST",
        f"/api/v1/accounting/periods/generate?fiscal_year={foreign_year['id']}",
    )
    assert generate.status_code == 404, generate.text

    status = await api_request(
        admin_app, "GET", f"/api/v1/accounting/years/{foreign_year['id']}/status"
    )
    assert status.status_code == 404, status.text

    close = await api_request(
        admin_app,
        "POST",
        f"/api/v1/accounting/years/{foreign_year['id']}/close"
        f"?retained_earnings_account={own_cash['id']}",
    )
    assert close.status_code == 404, close.text
