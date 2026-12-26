"""Fixtures of the labels suites: a shop with stock data, and a second tenant."""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import clear_module_enabled_cache
from labels_helpers import ADMIN_DSN, Shop, drop_tenant, make_shop


@pytest_asyncio.fixture
async def shop() -> AsyncIterator[Shop]:
    """A tenant with an admin, a stock user, two items, warehouses and a stock entry."""
    admin = await asyncpg.connect(ADMIN_DSN)
    made: Shop | None = None
    try:
        made = await make_shop(admin, "shop")
        yield made
    finally:
        if made is not None:
            await drop_tenant(admin, made.tenant_id)
        clear_module_enabled_cache()
        invalidate_all_cached()
        await close_pool()
        await admin.close()


@pytest_asyncio.fixture
async def other_shop(shop: Shop) -> AsyncIterator[Shop]:
    """A second tenant with data of its own."""
    made = await make_shop(shop.admin_connection, "other")
    try:
        yield made
    finally:
        await drop_tenant(shop.admin_connection, made.tenant_id)
