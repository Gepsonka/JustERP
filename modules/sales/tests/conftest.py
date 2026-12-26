"""Shared fixtures for the sales module db tests (issue #48).

``sales_tenants`` seeds one shop tenant (Tenant Admin, Sales User, Sales
Manager, Stock User, Visitor) plus a second tenant — the same shape as
the CRM and inventory suites. Module enablement is per test: the base
tenant enables ``core``, ``crm``, ``inventory`` and ``sales``; tests
needing ``masterdata`` or ``printing`` enable them explicitly. Every
test deletes what it seeds. The pool teardown below keeps engine
connections from leaking across tests.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.sdk import build_engine_registries
from erp_core.services import get_service_registry, set_service_registry
from erp_core.testing import clear_module_enabled_cache
from sales_helpers import ADMIN_DSN, add_user, cleanup_tenant, make_member

BASE_MODULES = ("core", "crm", "inventory", "sales")


@pytest_asyncio.fixture
async def sales_tenants() -> AsyncIterator[dict[str, Any]]:
    """Shop tenant (admin/seller/manager/stocker/visitor) plus a second tenant."""
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = shop["tenant_id"]
    seller = await add_user(admin, tenant_id, "seller", "Sales User")
    manager = await add_user(admin, tenant_id, "manager", "Sales Manager")
    stocker = await add_user(admin, tenant_id, "stocker", "Stock User")
    visitor = await add_user(admin, tenant_id, "visitor", "Visitor")
    other = await make_member(admin, "other", ["Tenant Admin"])
    for tenant, modules in (
        (tenant_id, BASE_MODULES),
        (other["tenant_id"], BASE_MODULES),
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
                "stocker": stocker,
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
                    seller["user_id"],
                    manager["user_id"],
                    stocker["user_id"],
                    visitor["user_id"],
                ],
            )
            await cleanup_tenant(admin, other["tenant_id"], [other["user_id"]])
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await close_pool()
            await admin.close()


@pytest_asyncio.fixture
async def module_services() -> AsyncIterator[None]:
    """The installed modules' services (``printing.formats``), registered as at startup."""
    previous = get_service_registry()
    await build_engine_registries()
    try:
        yield
    finally:
        set_service_registry(previous)


@pytest_asyncio.fixture(autouse=True)
async def close_engine_pool() -> AsyncIterator[None]:
    """Drop engine-pool connections after every module test."""
    yield
    await close_pool()
