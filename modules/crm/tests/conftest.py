"""Shared fixtures for the CRM module db tests (issue #47).

``crm_tenants`` seeds one shop tenant (Tenant Admin, Sales User, Sales
Manager, Visitor) plus a second tenant — the same shape as the
summary-route suite — and deletes everything afterwards. The pool
teardown below keeps engine connections from leaking across tests.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest_asyncio
from crm_helpers import ADMIN_DSN, add_user, make_member
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import delete_identity_user


@pytest_asyncio.fixture
async def crm_tenants() -> AsyncIterator[dict[str, Any]]:
    """Shop tenant (admin/seller/manager/visitor) plus a second tenant."""
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = shop["tenant_id"]
    seller = await add_user(admin, tenant_id, "seller", "Sales User")
    manager = await add_user(admin, tenant_id, "manager", "Sales Manager")
    visitor = await add_user(admin, tenant_id, "visitor", "Visitor")
    other = await make_member(admin, "other", ["Tenant Admin"])
    for tenant, modules in (
        (tenant_id, ("core", "crm")),
        (other["tenant_id"], ("core", "crm")),
    ):
        for module in modules:
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant,
                module,
            )
    try:
        yield {
            "tenant_id": tenant_id,
            "users": {
                "admin": {"tenant_id": tenant_id, "user_id": shop["user_id"]},
                "seller": seller,
                "manager": manager,
                "visitor": visitor,
            },
            "other": other,
        }
    finally:
        try:
            for tenant in (tenant_id, other["tenant_id"]):
                for table in ("customer", "contact", "address", "lead", "opportunity"):
                    await admin.execute(f"DELETE FROM crm.{table} WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant)
            for uid in (
                shop["user_id"],
                seller["user_id"],
                manager["user_id"],
                visitor["user_id"],
                other["user_id"],
            ):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            for tenant in (tenant_id, other["tenant_id"]):
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant)
            for uid in (
                shop["user_id"],
                seller["user_id"],
                manager["user_id"],
                visitor["user_id"],
                other["user_id"],
            ):
                await delete_identity_user(admin, uid)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def close_engine_pool() -> AsyncIterator[None]:
    """Drop engine-pool connections after every module test."""
    yield
    await close_pool()
