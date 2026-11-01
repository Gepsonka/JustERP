"""Shared helpers for the sales module db tests (issue #48).

One shop tenant (Tenant Admin, Sales User, Sales Manager, Stock User,
Visitor) plus a second tenant — the same shape as the CRM and inventory
suites. A third tenant with the module disabled covers the strict
absence (404) case. Every test deletes what it seeds.
"""

from __future__ import annotations

import os
import uuid
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from erp_api.main import create_app
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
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
        f"sal-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Sales {tag}",
        f"sal-{tag}-{tenant_id.hex[:12]}",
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
    """Add one more user with one role to an existing tenant."""
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"sal-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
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


async def enable_modules(admin: asyncpg.Connection, tenant_id: UUID, *modules: str) -> None:
    """Enable extra modules for a tenant (masterdata / printing per test)."""
    for module in modules:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
            module,
        )
    clear_module_enabled_cache()
    invalidate_all_cached()
    invalidate_feature_cache()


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


async def cleanup_tenant(admin: asyncpg.Connection, tenant_id: UUID, user_ids: list[UUID]) -> None:
    """Delete everything a test seeded for one tenant.

    Submitted sales documents and their lines stay (like submitted stock
    entries, the lifecycle guards freeze them), and so do the ledger rows
    the deliveries posted (the ``ledger_immutable`` trigger rejects DELETE
    for every role, by design). Everything left behind is tenant-scoped
    and the tenant itself is deleted, so nothing leaks across tests.
    """
    for parent, line in (
        ("delivery_note", "delivery_note_line"),
        ("sales_order", "sales_order_line"),
    ):
        await admin.execute(
            f"DELETE FROM sales.{line} l USING sales.{parent} e"
            " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
            tenant_id,
        )
        await admin.execute(
            f"DELETE FROM sales.{parent} WHERE tenant_id = $1 AND docstatus = 0", tenant_id
        )
    await admin.execute("DELETE FROM sales.quotation_line WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM sales.quotation WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM sales.item_price WHERE tenant_id = $1", tenant_id)
    await admin.execute(
        "DELETE FROM inventory.stock_entry_line l USING inventory.stock_entry e"
        " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM inventory.stock_entry WHERE tenant_id = $1 AND docstatus = 0",
        tenant_id,
    )
    for table in ("item", "warehouse"):
        await admin.execute(f"DELETE FROM inventory.{table} WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM inventory.reorder_state WHERE tenant_id = $1", tenant_id)
    for table in ("customer", "contact"):
        await admin.execute(f"DELETE FROM crm.{table} WHERE tenant_id = $1", tenant_id)
    await admin.execute(
        "DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id
    )
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    for user_id in user_ids:
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    for user_id in user_ids:
        await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
    clear_module_enabled_cache()
    invalidate_all_cached()
    invalidate_feature_cache()
    await close_pool()
