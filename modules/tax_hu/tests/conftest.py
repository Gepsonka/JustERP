"""Fixtures for the Hungary tax pack tests (issue #63)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import asyncpg
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_tax_hu import module as tax_hu_module
from tax_hu_helpers import cleanup_tenant, connect_admin, make_tenant


@dataclass
class _TenantContext:
    tenant_id: UUID
    connection: asyncpg.Connection


@pytest_asyncio.fixture
async def tax_hu_tenant() -> AsyncIterator[dict[str, Any]]:
    """One Tenant Admin tenant with the pack seeded through its install hook."""
    admin = await connect_admin()
    member = await make_tenant(admin, "books")
    await tax_hu_module.on_install(
        _TenantContext(tenant_id=member["tenant_id"], connection=admin)  # type: ignore[arg-type]
    )
    try:
        yield {**member, "admin": admin}
    finally:
        try:
            await cleanup_tenant(admin, member["tenant_id"], member["user_id"])
        finally:
            invalidate_all_cached()
            await close_pool()
            await admin.close()
