"""Shared fixtures for the purchasing module db tests (issue #49).

One shop tenant with purchase roles plus a second tenant — the same
shape as the CRM and inventory suites. Ordering items and warehouses
reads the inventory masters through the stock roles, and submitting a
receipt posts stock through the inventory create/submit grants, so flow
users hold a stock role next to their purchase one (see the user
guide); the permission matrix pins exactly where the purchase grants
end. Every test deletes what it seeds.
"""

from __future__ import annotations

import os
import uuid
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from erp_api.main import create_app
from erp_core.deps import RequestContext, get_request_context
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)


async def make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    """Seed one tenant with one member user holding ``roles``."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"pur49-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Pur49 {tag}",
        f"p49-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    """Add one more user with one role to an existing tenant.

    The role row is shared when it already exists (unlike the sibling
    suites, tests here add several users holding the same purchase
    role), so every created user is found again at cleanup time.
    """
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"pur49-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
    )
    if role_id is None:
        role_id = await admin.fetchval(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
            uuid.uuid4(),
            tenant_id,
            role,
        )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


def app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    """API app with the request identity overridden (like the other suites)."""
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def api_request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    """One hermetic request against ``app``."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def tenant_user_ids(admin: asyncpg.Connection, tenant_id: UUID) -> list[UUID]:
    """Every user row pointing at ``tenant_id`` (tests may add users mid-test)."""
    rows = await admin.fetch('SELECT id FROM core."user" WHERE active_tenant_id = $1', tenant_id)
    return [UUID(str(row["id"])) for row in rows]


async def cleanup_tenant(admin: asyncpg.Connection, tenant_id: UUID, user_ids: list[UUID]) -> None:
    """Delete everything a test seeded for one tenant.

    Ledger rows (``stock_ledger_entry``) stay: the ``ledger_immutable``
    trigger rejects DELETE for every role, by design (§20). Submitted
    and cancelled purchasing documents (and their lines) stay too: the
    lifecycle guards freeze them, so only drafts delete. Everything left
    behind is tenant-scoped and the tenant itself is deleted, so nothing
    leaks across tests; the private stack is dropped with the ticket
    anyway.
    """
    await admin.execute(
        "DELETE FROM purchasing.purchase_receipt_line l USING purchasing.purchase_receipt e"
        " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM purchasing.purchase_receipt WHERE tenant_id = $1 AND docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM purchasing.purchase_order_line l USING purchasing.purchase_order e"
        " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM purchasing.purchase_order WHERE tenant_id = $1 AND docstatus = 0",
        tenant_id,
    )
    for table in ("supplier",):
        await admin.execute(f"DELETE FROM purchasing.{table} WHERE tenant_id = $1", tenant_id)
    await admin.execute(
        "DELETE FROM inventory.stock_entry_line l USING inventory.stock_entry e"
        " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM inventory.stock_entry WHERE tenant_id = $1 AND docstatus = 0", tenant_id
    )
    for table in ("item", "warehouse"):
        await admin.execute(f"DELETE FROM inventory.{table} WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    for user_id in dict.fromkeys([*user_ids, *await tenant_user_ids(admin, tenant_id)]):
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
