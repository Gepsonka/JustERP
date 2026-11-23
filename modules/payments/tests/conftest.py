"""Shared fixtures for the payments module db tests (issue #61)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest_asyncio
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from payments_helpers import (
    add_user,
    cleanup_tenant,
    connect_admin,
    make_member,
    seed_chart,
)

BASE_MODULES = ("core", "accounting", "invoicing", "payments")


async def _enable(admin: asyncpg.Connection, tenant_id: Any, modules: tuple[str, ...]) -> None:
    for module in modules:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
            module,
        )


@pytest_asyncio.fixture
async def payments_tenants() -> AsyncIterator[dict[str, Any]]:
    """Money tenant (admin/clerk/manager/reconciler/visitor) plus another tenant."""
    admin = await connect_admin()
    books_admin = await make_member(admin, "books", ["Tenant Admin"])
    tenant_id = books_admin["tenant_id"]
    clerk = await add_user(admin, tenant_id, "clerk", "Payments User")
    manager = await add_user(admin, tenant_id, "manager", "Payments Manager")
    reconciler = await add_user(admin, tenant_id, "reconciler", "Bank Reconciliation")
    visitor = await add_user(admin, tenant_id, "visitor", "Visitor")
    other = await make_member(admin, "other", ["Tenant Admin"])
    for tenant in (tenant_id, other["tenant_id"]):
        await _enable(admin, tenant, BASE_MODULES)
    accounts = await seed_chart(admin, tenant_id, tag="PAY")
    other_accounts = await seed_chart(admin, other["tenant_id"], tag="OTH")
    try:
        yield {
            "tenant_id": tenant_id,
            "accounts": accounts,
            "other_accounts": other_accounts,
            "users": {
                "admin": {"tenant_id": tenant_id, "user_id": books_admin["user_id"]},
                "clerk": clerk,
                "manager": manager,
                "reconciler": reconciler,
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
                    clerk["user_id"],
                    manager["user_id"],
                    reconciler["user_id"],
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
async def fx_tenant(payments_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The money tenant with Master data, USD/JPY/KWD and JPY/KWD quotes."""
    admin = await connect_admin()
    tenant_id = payments_tenants["tenant_id"]
    try:
        await _enable(admin, tenant_id, ("masterdata",))
        ids: dict[str, Any] = {}
        for code, name, places in (
            ("USD", "US Dollar", 2),
            ("JPY", "Japanese Yen", 0),
            ("KWD", "Kuwaiti Dinar", 3),
        ):
            ids[code] = await admin.fetchval(
                "INSERT INTO masterdata.currency"
                " (tenant_id, name, code, currency_name, decimal_places, owner_id)"
                " VALUES ($1, $2, $3, $4, $5, $6)"
                " ON CONFLICT DO NOTHING RETURNING id",
                tenant_id,
                f"CURR-{code}",
                code,
                name,
                places,
                payments_tenants["users"]["admin"]["user_id"],
            )
            if ids[code] is None:
                ids[code] = await admin.fetchval(
                    "SELECT id FROM masterdata.currency WHERE tenant_id = $1 AND code = $2",
                    tenant_id,
                    code,
                )
        for code, rate in (("JPY", "0.0067"), ("KWD", "2.48")):
            exists = await admin.fetchval(
                "SELECT 1 FROM masterdata.currency_rate"
                " WHERE tenant_id = $1 AND from_currency = $2 AND to_currency = $3"
                " AND rate_date = '2026-02-15'",
                tenant_id,
                ids[code],
                ids["USD"],
            )
            if exists is None:
                await admin.execute(
                    "INSERT INTO masterdata.currency_rate"
                    " (tenant_id, name, from_currency, to_currency, rate_date, rate, owner_id)"
                    " VALUES ($1, $2, $3, $4, '2026-02-15', $5, $6)",
                    tenant_id,
                    f"FX-{code}-USD",
                    ids[code],
                    ids["USD"],
                    rate,
                    payments_tenants["users"]["admin"]["user_id"],
                )
        payments_tenants["currencies"] = ids
        yield payments_tenants
    finally:
        try:
            await admin.execute(
                "DELETE FROM masterdata.currency_rate WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM masterdata.currency WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'masterdata'",
                tenant_id,
            )
        finally:
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()
