"""Draft-ownership tests (issue #59 review, item 17).

The permission matrix promises draft edits stay with managers: a user
with only `if_owner` write grants cannot change another user's draft,
while the owner, managers and Tenant Admins edit freely through real
PATCHes.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_accounting_helpers import app_for, create_doc, patch_doc

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def test_non_owner_cannot_edit_another_draft(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    clerk_app = app_for(accounting_tenants["users"]["accounts_user"], ("Accounts User",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    cash = await create_doc(
        admin_app, ACCOUNT, {"account_code": "O-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await create_doc(
        admin_app,
        ACCOUNT,
        {"account_code": "O-4000", "account_name": "Sales", "root_type": "Income"},
    )
    lines = [
        {"account": cash["id"], "debit": "10", "credit": "0"},
        {"account": income["id"], "debit": "0", "credit": "10"},
    ]
    managers_draft = await create_doc(
        manager_app, ENTRY, {"posting_date": "2026-02-01", "remarks": "mine", "lines": lines}
    )
    clerks_draft = await create_doc(
        clerk_app, ENTRY, {"posting_date": "2026-02-01", "remarks": "mine", "lines": lines}
    )

    intrude = await patch_doc(clerk_app, ENTRY, managers_draft, {"remarks": "hijacked"})
    assert intrude.status_code == 400, intrude.text
    assert "manager" in intrude.text.lower()

    own = await patch_doc(clerk_app, ENTRY, clerks_draft, {"remarks": "updated"})
    assert own.status_code == 200, own.text

    manage = await patch_doc(
        manager_app,
        ENTRY,
        {**clerks_draft, "version": own.json()["version"]},
        {"remarks": "managed"},
    )
    assert manage.status_code == 200, manage.text
