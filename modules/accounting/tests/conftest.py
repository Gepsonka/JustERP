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
from test_accounting_helpers import ADMIN_DSN, add_user, cleanup_tenant, make_member
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached


@pytest_asyncio.fixture
async def accounting_tenants() -> AsyncIterator[dict[str, Any]]:
    """Bookkeeping tenant (admin/accounts user/manager/visitor) plus a second tenant."""
    admin = await asyncpg.connect(ADMIN_DSN)
    books_admin = await make_member(admin, "books", ["Tenant Admin"])
    tenant_id = books_admin["tenant_id"]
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
                "admin": {"tenant_id": tenant_id, "user_id": books_admin["user_id"]},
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
                    books_admin["user_id"],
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


@pytest_asyncio.fixture
async def fx_tenant(accounting_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The bookkeeping tenant with masterdata enabled plus JPY/KWD/USD rows.

    Exercises the currency-places path (`_currency_places`, the code
    check and the trigger's `masterdata.currency` lookup): JPY carries
    0 places, KWD 3, USD 2.
    """
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = accounting_tenants["tenant_id"]
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'masterdata', 'enabled')"
            " ON CONFLICT DO NOTHING",
            tenant_id,
        )
        for code, name, places in (
            ("USD", "US Dollar", 2),
            ("JPY", "Japanese Yen", 0),
            ("KWD", "Kuwaiti Dinar", 3),
        ):
            await admin.execute(
                "INSERT INTO masterdata.currency"
                " (tenant_id, name, code, currency_name, decimal_places, owner_id)"
                " VALUES ($1, $2, $3, $4, $5, $6)"
                " ON CONFLICT DO NOTHING",
                tenant_id,
                f"CURR-{code}",
                code,
                name,
                places,
                accounting_tenants["users"]["admin"]["user_id"],
            )
        yield accounting_tenants
    finally:
        try:
            await admin.execute("DELETE FROM masterdata.currency WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'masterdata'",
                tenant_id,
            )
        finally:
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def close_engine_pool() -> AsyncIterator[None]:
    """Drop engine-pool connections after every module test."""
    yield
    await close_pool()
