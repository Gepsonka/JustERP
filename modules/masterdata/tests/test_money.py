"""Currency rounding and conversion tests (issue #45, ARCHITECTURE.md §20).

Rounding is pure and exact — Decimal only, never float. Rate lookup and
conversion run against the real tables, seeded by ``ensure_fixtures``.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_masterdata.errors import MissingRateError, UnknownCurrencyError
from erp_masterdata.fixtures import ensure_fixtures
from erp_masterdata.money import convert_currency, get_rate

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
            f"md45-{user_id.hex}@test.example",
        )
        await conn.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            f"Masterdata45 {tenant_id.hex[:12]}",
            f"md45-{tenant_id.hex[:12]}",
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
    rows = await conn.fetch(
        "select id, code from masterdata.currency where tenant_id = $1", tenant_id
    )
    return {str(row["code"]): UUID(str(row["id"])) for row in rows}


async def test_rate_lookup_prefers_latest_and_inverse(tenant: UUID) -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        ids = await _ids(conn, tenant)
        await conn.execute(
            "INSERT INTO masterdata.currency_rate (tenant_id, name, from_currency,"
            " to_currency, rate_date, rate) VALUES ($1, $2, $3, $4, $5, $6)",
            tenant,
            "FX-1",
            ids["USD"],
            ids["EUR"],
            date(2026, 1, 1),
            Decimal("0.90"),
        )
        await conn.execute(
            "INSERT INTO masterdata.currency_rate (tenant_id, name, from_currency,"
            " to_currency, rate_date, rate) VALUES ($1, $2, $3, $4, $5, $6)",
            tenant,
            "FX-2",
            ids["USD"],
            ids["EUR"],
            date(2026, 2, 1),
            Decimal("0.92"),
        )
        assert await get_rate(
            conn,
            tenant_id=tenant,
            from_currency=ids["USD"],
            to_currency=ids["EUR"],
            on_date=date(2026, 2, 15),
        ) == Decimal("0.92")
        assert await get_rate(
            conn,
            tenant_id=tenant,
            from_currency=ids["USD"],
            to_currency=ids["EUR"],
            on_date=date(2026, 1, 15),
        ) == Decimal("0.90")
        # The inverse pair derives EUR -> USD without a stored row.
        assert await get_rate(
            conn,
            tenant_id=tenant,
            from_currency=ids["EUR"],
            to_currency=ids["USD"],
            on_date=date(2026, 2, 15),
        ) == pytest.approx(Decimal("1") / Decimal("0.92"))
        assert await get_rate(
            conn,
            tenant_id=tenant,
            from_currency=ids["USD"],
            to_currency=ids["USD"],
            on_date=date(2026, 2, 15),
        ) == Decimal(1)
    finally:
        await conn.close()


async def test_rate_lookup_missing_raises(tenant: UUID) -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        ids = await _ids(conn, tenant)
        with pytest.raises(MissingRateError):
            await get_rate(
                conn,
                tenant_id=tenant,
                from_currency=ids["USD"],
                to_currency=ids["EUR"],
                on_date=date(2026, 1, 1),
            )
        # Unknown ids simply match no quote; conversion names the bad id
        # when a quote exists (see the convert test below).
        with pytest.raises(MissingRateError):
            await get_rate(
                conn,
                tenant_id=tenant,
                from_currency=uuid.uuid4(),
                to_currency=ids["EUR"],
                on_date=date(2026, 1, 1),
            )
    finally:
        await conn.close()


async def test_convert_currency_rounds_to_target(tenant: UUID) -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        ids = await _ids(conn, tenant)
        await conn.execute(
            "INSERT INTO masterdata.currency_rate (tenant_id, name, from_currency,"
            " to_currency, rate_date, rate) VALUES ($1, $2, $3, $4, $5, $6)",
            tenant,
            "FX-3",
            ids["USD"],
            ids["EUR"],
            date(2026, 3, 1),
            Decimal("0.90"),
        )
        converted = await convert_currency(
            conn,
            tenant_id=tenant,
            amount=Decimal("10"),
            from_currency=ids["USD"],
            to_currency=ids["EUR"],
            on_date=date(2026, 3, 2),
        )
        assert converted == Decimal("9.00")
        # JPY keeps whole yen: 10 USD at 149.6 JPY/USD rounds to 1496.
        await conn.execute(
            "INSERT INTO masterdata.currency_rate (tenant_id, name, from_currency,"
            " to_currency, rate_date, rate) VALUES ($1, $2, $3, $4, $5, $6)",
            tenant,
            "FX-4",
            ids["USD"],
            ids["JPY"],
            date(2026, 3, 1),
            Decimal("149.6"),
        )
        assert await convert_currency(
            conn,
            tenant_id=tenant,
            amount=Decimal("10"),
            from_currency=ids["USD"],
            to_currency=ids["JPY"],
            on_date=date(2026, 3, 2),
        ) == Decimal("1496")
        # With a quote present, a deleted currency is named, not hidden.
        await conn.execute(
            "update masterdata.currency set deleted_at = now()"
            " where tenant_id = $1 and code = 'EUR'",
            tenant,
        )
        with pytest.raises(UnknownCurrencyError):
            await convert_currency(
                conn,
                tenant_id=tenant,
                amount=Decimal("10"),
                from_currency=ids["USD"],
                to_currency=ids["EUR"],
                on_date=date(2026, 3, 2),
            )
    finally:
        await conn.close()
