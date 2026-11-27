"""Shared fixtures for the invoicing module db tests (issue #60).

One billing tenant (Tenant Admin, Invoicing User, Invoicing Manager,
Visitor) with a seeded chart of accounts plus a second tenant — the
same shape as the accounting suites — and deletes everything afterwards.
The pool teardown keeps engine connections from leaking across tests.
Sales/Purchasing conversions get their source modules enabled by the
extra fixtures below; the base tenant proves the module works without
them (§9.12).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache

try:
    from erp_tax_hu import module as tax_hu_module
except ImportError:  # pragma: no cover - workspace install without the pack
    tax_hu_module = None  # type: ignore[assignment]
from invoicing_helpers import (
    add_user,
    cleanup_tenant,
    connect_admin,
    make_member,
    seed_chart,
)

BASE_MODULES = ("core", "accounting", "invoicing")


async def _enable(admin: asyncpg.Connection, tenant_id: Any, modules: tuple[str, ...]) -> None:
    for module in modules:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
            module,
        )


@pytest_asyncio.fixture
async def invoicing_tenants() -> AsyncIterator[dict[str, Any]]:
    """Billing tenant (admin/clerk/manager/visitor) plus a second tenant."""
    admin = await connect_admin()
    books_admin = await make_member(admin, "books", ["Tenant Admin"])
    tenant_id = books_admin["tenant_id"]
    clerk = await add_user(admin, tenant_id, "clerk", "Invoicing User")
    manager = await add_user(admin, tenant_id, "manager", "Invoicing Manager")
    visitor = await add_user(admin, tenant_id, "visitor", "Visitor")
    other = await make_member(admin, "other", ["Tenant Admin"])
    for tenant in (tenant_id, other["tenant_id"]):
        await _enable(admin, tenant, BASE_MODULES)
    accounts = await seed_chart(admin, tenant_id, tag="INV")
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
async def sales_tenant(invoicing_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The billing tenant with CRM, Inventory and Sales enabled for conversions."""
    admin = await connect_admin()
    tenant_id = invoicing_tenants["tenant_id"]
    try:
        await _enable(admin, tenant_id, ("crm", "inventory", "sales"))
        yield invoicing_tenants
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.tenant_module"
                " WHERE tenant_id = $1 AND module IN ('crm', 'inventory', 'sales')",
                tenant_id,
            )
        finally:
            await admin.close()


@pytest_asyncio.fixture
async def purchasing_tenant(invoicing_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The billing tenant with Inventory and Purchasing enabled for conversions."""
    admin = await connect_admin()
    tenant_id = invoicing_tenants["tenant_id"]
    try:
        await _enable(admin, tenant_id, ("inventory", "purchasing"))
        yield invoicing_tenants
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.tenant_module"
                " WHERE tenant_id = $1 AND module IN ('inventory', 'purchasing')",
                tenant_id,
            )
        finally:
            await admin.close()


@pytest_asyncio.fixture
async def fx_tenant(invoicing_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The billing tenant with Master data, USD/JPY/KWD and a JPY quote.

    Exercises the currency-places path (JPY 0 places, KWD 3, USD 2) and
    the exchange-rate lookup from ``masterdata.currency_rate``.
    """
    admin = await connect_admin()
    tenant_id = invoicing_tenants["tenant_id"]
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
                invoicing_tenants["users"]["admin"]["user_id"],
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
                " AND rate_date = '2026-02-01'",
                tenant_id,
                ids[code],
                ids["USD"],
            )
            if exists is None:
                await admin.execute(
                    "INSERT INTO masterdata.currency_rate"
                    " (tenant_id, name, from_currency, to_currency, rate_date, rate, owner_id)"
                    " VALUES ($1, $2, $3, $4, '2026-02-01', $5, $6)",
                    tenant_id,
                    f"FX-{code}-USD",
                    ids[code],
                    ids["USD"],
                    rate,
                    invoicing_tenants["users"]["admin"]["user_id"],
                )
        invoicing_tenants["currencies"] = ids
        yield invoicing_tenants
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


async def _enable_hu(admin: asyncpg.Connection, tenant_id: Any) -> None:
    if tax_hu_module is None:
        pytest.fail(
            "erp_tax_hu is not installed: the Hungary reconciliation tests need"
            " the workspace install and must not skip silently"
        )
    await _enable(admin, tenant_id, ("tax_hu",))
    await tax_hu_module.on_install(
        type("Ctx", (), {"tenant_id": tenant_id, "connection": admin})()  # type: ignore[arg-type]
    )
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


async def _cleanup_hu(admin: asyncpg.Connection, tenant_id: Any) -> None:
    for table in ("tax_rate", "tax_category", "tax_settings"):
        await admin.execute(f"DELETE FROM tax_hu.{table} WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.tax_settings WHERE tenant_id = $1", tenant_id)
    await admin.execute(
        "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'", tenant_id
    )
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


@pytest_asyncio.fixture
async def hu_tenant(invoicing_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The billing tenant with the Hungary tax pack seeded and enabled."""
    admin = await connect_admin()
    tenant_id = invoicing_tenants["tenant_id"]
    await _enable(admin, tenant_id, ("tax_hu",))
    await tax_hu_module.on_install(
        type("Ctx", (), {"tenant_id": tenant_id, "connection": admin})()  # type: ignore[arg-type]
    )
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()
    try:
        yield invoicing_tenants
    finally:
        try:
            for table in ("tax_rate", "tax_category", "tax_settings"):
                await admin.execute(f"DELETE FROM tax_hu.{table} WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.tax_settings WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
                tenant_id,
            )
        finally:
            invalidate_feature_cache(str(tenant_id))
            clear_module_enabled_cache()
            await admin.close()


@pytest_asyncio.fixture
async def hu_fx_tenant(fx_tenant: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The FX tenant with the Hungary pack seeded and enabled."""
    admin = await connect_admin()
    tenant_id = fx_tenant["tenant_id"]
    try:
        await _enable_hu(admin, tenant_id)
        yield fx_tenant
    finally:
        try:
            await _cleanup_hu(admin, tenant_id)
        finally:
            await admin.close()


@pytest_asyncio.fixture
async def hu_sales_tenant(sales_tenant: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """Sales conversion tenant with the Hungary pack seeded and enabled."""
    admin = await connect_admin()
    tenant_id = sales_tenant["tenant_id"]
    try:
        await _enable_hu(admin, tenant_id)
        yield sales_tenant
    finally:
        try:
            await _cleanup_hu(admin, tenant_id)
        finally:
            await admin.close()


@pytest_asyncio.fixture
async def hu_purchasing_tenant(
    purchasing_tenant: dict[str, Any],
) -> AsyncIterator[dict[str, Any]]:
    """Purchasing conversion tenant with the Hungary pack seeded and enabled."""
    admin = await connect_admin()
    tenant_id = purchasing_tenant["tenant_id"]
    try:
        await _enable_hu(admin, tenant_id)
        yield purchasing_tenant
    finally:
        try:
            await _cleanup_hu(admin, tenant_id)
        finally:
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def close_engine_pool() -> AsyncIterator[None]:
    """Drop engine-pool connections after every module test."""
    yield
    await close_pool()
