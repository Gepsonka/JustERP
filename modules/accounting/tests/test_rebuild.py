"""General-ledger rebuild tests (issue #59, ARCHITECTURE.md §20).

``Account balances always equal the ledger sum``: post a voucher
through the real API, assert the cache matches, corrupt the cache
behind the service's back, and assert ``rebuild_balances`` repairs it
exactly — and reports zero drift on a clean cache. The cache is
derived, never edited.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from accounting_helpers import ADMIN_DSN, api_request, app_for
from erp_core.ledger import rebuild_balances

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def test_rebuild_repairs_a_corrupted_balance_cache(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    cash = await _create(
        app, ACCOUNT, {"account_code": "RB-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        app, ACCOUNT, {"account_code": "RB-4000", "account_name": "Sales", "root_type": "Income"}
    )
    entry = await _create(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {"account": cash["id"], "debit": "100", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "100"},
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

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        clean = await rebuild_balances(admin, tenant_id=tenant_id, entity_key="accounting.GLEntry")
        assert clean.fixed == 0

        await admin.execute(
            "UPDATE accounting.gl_entry_balance SET debit = 999"
            " WHERE tenant_id = $1 AND account = $2",
            tenant_id,
            UUID(cash["id"]),
        )
        drifted = await rebuild_balances(
            admin, tenant_id=tenant_id, entity_key="accounting.GLEntry"
        )
        assert drifted.fixed == 1

        repaired = await admin.fetchval(
            "SELECT debit FROM accounting.gl_entry_balance WHERE tenant_id = $1 AND account = $2",
            tenant_id,
            UUID(cash["id"]),
        )
        assert Decimal(str(repaired)) == Decimal(100)
        again = await rebuild_balances(admin, tenant_id=tenant_id, entity_key="accounting.GLEntry")
        assert again.fixed == 0
    finally:
        await admin.close()
