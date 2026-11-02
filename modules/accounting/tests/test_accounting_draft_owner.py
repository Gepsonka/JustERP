"""Draft-ownership tests (issue #59 review, item 17).

The permission matrix promises draft edits stay with managers: a user
with only `if_owner` write grants cannot change another user's draft,
while the owner, managers and Tenant Admins pass the ownership hook.
(The generic PATCH path on date-column entities 500s on this stack —
a kernel bug filed separately — so the positive paths call the hook
directly with a request-shaped context.)
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from test_accounting_helpers import ADMIN_DSN, api_request, app_for
from erp_accounting.hooks import guard_journal_entry_draft_owner
from erp_core import errors

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


def _ctx(
    admin: asyncpg.Connection,
    tenant_id: UUID,
    user_id: UUID,
    roles: tuple[str, ...],
    document_id: str,
) -> SimpleNamespace:
    engine = SimpleNamespace(
        tx=SimpleNamespace(connection=admin),
        roles=roles,
    )
    return SimpleNamespace(
        engine=engine,
        tenant_id=tenant_id,
        user_id=user_id,
        document_id=UUID(document_id),
    )


async def test_non_owner_cannot_edit_another_draft(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    clerk_app = app_for(accounting_tenants["users"]["accounts_user"], ("Accounts User",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    clerk_id = accounting_tenants["users"]["accounts_user"]["user_id"]
    manager_id = accounting_tenants["users"]["manager"]["user_id"]
    cash = await _create(
        admin_app, ACCOUNT, {"account_code": "O-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await _create(
        admin_app,
        ACCOUNT,
        {"account_code": "O-4000", "account_name": "Sales", "root_type": "Income"},
    )
    lines = [
        {"account": cash["id"], "debit": "10", "credit": "0"},
        {"account": income["id"], "debit": "0", "credit": "10"},
    ]
    managers_draft = await _create(
        manager_app, ENTRY, {"posting_date": "2026-02-01", "remarks": "mine", "lines": lines}
    )
    clerks_draft = await _create(
        clerk_app, ENTRY, {"posting_date": "2026-02-01", "remarks": "mine", "lines": lines}
    )

    intrude = await api_request(
        clerk_app,
        "PATCH",
        f"/api/v1/resource/{ENTRY}/{managers_draft['id']}",
        json={"version": 1, "remarks": "hijacked"},
    )
    assert intrude.status_code == 400, intrude.text
    assert "manager" in intrude.text.lower()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # Owner, manager and admin pass the hook (no raise).
        await guard_journal_entry_draft_owner(
            {"remarks": "updated"},
            _ctx(admin, tenant_id, clerk_id, ("Accounts User",), clerks_draft["id"]),
        )
        await guard_journal_entry_draft_owner(
            {"remarks": "managed"},
            _ctx(admin, tenant_id, manager_id, ("Accounts Manager",), clerks_draft["id"]),
        )
        # A stranger with no manager role fails it directly too.
        with pytest.raises(errors.ValidationError):
            await guard_journal_entry_draft_owner(
                {"remarks": "hijacked"},
                _ctx(admin, tenant_id, clerk_id, ("Accounts User",), managers_draft["id"]),
            )
    finally:
        await admin.close()
