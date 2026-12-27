"""Suspending a tenant and reopening it (issue #397).

Nobody works in a suspended tenant, neither people nor service accounts: every
request answers 403 (:class:`erp_core.errors.TenantSuspendedError`), the worker
leaves its jobs and events where they are, and its invitations can't be
accepted. Nothing is deleted. Suspending is the operator's business, so only
the CLI does it (``erp tenant suspend`` and ``erp tenant resume``).
"""

from __future__ import annotations

import json
from typing import Any, Final
from uuid import UUID

__all__ = ["TENANT_ACTIVE", "TENANT_SUSPENDED", "is_suspended", "set_tenant_status"]

TENANT_ACTIVE: Final = "active"
TENANT_SUSPENDED: Final = "suspended"

#: What the audit log calls a change to each status.
_ACTIONS: Final = {TENANT_ACTIVE: "resume", TENANT_SUSPENDED: "suspend"}


async def is_suspended(connection: Any, tenant_id: UUID) -> bool:
    """Whether the tenant is suspended right now (an unknown one is not)."""
    status = await connection.fetchval("SELECT status FROM core.tenant WHERE id = $1", tenant_id)
    return bool(status == TENANT_SUSPENDED)


async def set_tenant_status(connection: Any, tenant_id: UUID, status: str, *, reason: str) -> bool:
    """Suspend or reopen a tenant and write down why; ``False`` when it was so already.

    Runs in the caller's transaction on a connection without a tenant. The
    reason is in the tenant's own audit log, where its administrators can read
    it.
    """
    # Late: the tables' own hooks need the modules that need the names above.
    from erp_core.data import insert, update
    from erp_core.tables import CHANGE_LOG, TENANT

    # Not FOR UPDATE: that waits for every open write of the tenant, whose rows
    # refer to this one, and a busy tenant could hardly be suspended.
    before = await connection.fetchval(
        "SELECT status FROM core.tenant WHERE id = $1 FOR NO KEY UPDATE", tenant_id
    )
    if before is None:
        raise LookupError(f"unknown tenant {tenant_id}")
    if before == status:
        return False
    await update(connection, TENANT, tenant_id, {"status": status})
    await insert(
        connection,
        CHANGE_LOG,
        {
            "entity": "core.tenant",
            "document_id": tenant_id,
            "action": _ACTIONS[status],
            "diff": json.dumps({"status": {"old": before, "new": status}, "reason": reason}),
        },
        tenant_id=tenant_id,
    )
    return True
