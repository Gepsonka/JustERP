"""Shared fixtures for the accounting module db tests (issue #59).

``accounting_tenants`` seeds one bookkeeping tenant (Tenant Admin,
Accounts User, Accounts Manager, Visitor) plus a second tenant — the
same shape as the inventory suites — and deletes everything afterwards.
The pool teardown below keeps engine connections from leaking across
tests.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest_asyncio
from accounting_helpers import ADMIN_DSN, add_user, cleanup_tenant, make_member
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached


@pytest_asyncio.fixture
async def accounting_tenants() -> AsyncIterator[dict[str, Any]]:
    """Bookkeeping tenant (admin/accounts user/manager/visitor) plus a second tenant."""
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_member(admin, "books", ["Tenant Admin"])
    tenant_id = shop["tenant_id"]
    accounts_user = await add_user(admin, tenant_id, "clerk", "Accounts User")
    manager = await add_user(admin, tenant_id, "controller", "Accounts Manager")
    visitor = await add_user(admin, tenant_id, "visitor", "Visitor")
    other = await make_member(admin, "other", ["Tenant Admin"])
    for tenant, modules in (
        (tenant_id, ("core", "accounting")),
        (other["tenant_id"], ("core", "accounting")),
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
                "accounts_user": accounts_user,
                "manager": manager,
                "visitor": visitor,
            },
            "other": other,
        }
    finally:
        try:
            await cleanup_tenant(
                admin,
                tenant_id,
                [
                    shop["user_id"],
                    accounts_user["user_id"],
                    manager["user_id"],
                    visitor["user_id"],
                ],
            )
            await cleanup_tenant(admin, other["tenant_id"], [other["user_id"]])
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            await close_pool()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def close_engine_pool() -> AsyncIterator[None]:
    """Drop engine-pool connections after every module test."""
    yield
    await close_pool()
