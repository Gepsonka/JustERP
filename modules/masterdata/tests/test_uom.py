"""Unit-of-measure conversion tests (issue #45, ARCHITECTURE.md §20).

Graph resolution is pure (chains, cycles, direction, categories);
``convert_uom`` runs it against the real tables seeded by fixtures.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_masterdata.errors import (
    MissingConversionError,
    UnknownUomError,
    UomCategoryError,
)
from erp_masterdata.fixtures import ensure_fixtures
from erp_masterdata.uom import convert_uom

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def tenant() -> AsyncIterator[UUID]:
    conn = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await conn.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            user_id,
            f"uom45-{user_id.hex}@test.example",
        )
        await conn.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            f"Uom45 {tenant_id.hex[:12]}",
            f"uom45-{tenant_id.hex[:12]}",
        )
        await conn.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
        await ensure_fixtures(conn, tenant_id=tenant_id, user_id=user_id)
        yield tenant_id
    finally:
        for table in ("currency_rate", "currency", "uom_conversion", "uom", "country"):
            await conn.execute(f"DELETE FROM masterdata.{table} WHERE tenant_id = $1", tenant_id)
        await conn.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await conn.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await conn.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        await conn.close()
        await close_pool()


async def _ids(conn: asyncpg.Connection, tenant_id: UUID) -> dict[str, UUID]:
    rows = await conn.fetch("select id, symbol from masterdata.uom where tenant_id = $1", tenant_id)
    return {str(row["symbol"]): UUID(str(row["id"])) for row in rows}


async def test_convert_uom_direct_inverse_and_chain(tenant: UUID) -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        ids = await _ids(conn, tenant)
        assert await convert_uom(
            conn,
            tenant_id=tenant,
            quantity=Decimal("2"),
            from_uom=ids["kg"],
            to_uom=ids["g"],
        ) == Decimal("2000")
        assert await convert_uom(
            conn,
            tenant_id=tenant,
            quantity=Decimal("2000"),
            from_uom=ids["g"],
            to_uom=ids["kg"],
        ) == Decimal("2")
        # Chained through the stored pairs: t -> kg -> g.
        assert await convert_uom(
            conn,
            tenant_id=tenant,
            quantity=Decimal("1"),
            from_uom=ids["t"],
            to_uom=ids["g"],
        ) == Decimal("1000000")
        assert await convert_uom(
            conn,
            tenant_id=tenant,
            quantity=Decimal("3"),
            from_uom=ids["kg"],
            to_uom=ids["kg"],
        ) == Decimal("3")
    finally:
        await conn.close()


async def test_convert_uom_cross_category_rejected(tenant: UUID) -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        ids = await _ids(conn, tenant)
        with pytest.raises(UomCategoryError):
            await convert_uom(
                conn,
                tenant_id=tenant,
                quantity=Decimal("1"),
                from_uom=ids["kg"],
                to_uom=ids["m"],
            )
    finally:
        await conn.close()


async def test_convert_uom_unknown_unit(tenant: UUID) -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        ids = await _ids(conn, tenant)
        with pytest.raises(UnknownUomError):
            await convert_uom(
                conn,
                tenant_id=tenant,
                quantity=Decimal("1"),
                from_uom=uuid.uuid4(),
                to_uom=ids["kg"],
            )
        # Same category but no path: `unit` converts to nothing.
        with pytest.raises(MissingConversionError):
            await convert_uom(
                conn,
                tenant_id=tenant,
                quantity=Decimal("1"),
                from_uom=ids["unit"],
                to_uom=ids["pc"],
            )
    finally:
        await conn.close()
