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
from erp_core.testing import create_identity_user, delete_identity_user
from erp_masterdata.errors import MissingRateError, UnknownCurrencyError
from erp_masterdata.fixtures import ensure_fixtures
from erp_masterdata.money import CurrencyService, convert_currency, get_rate

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def tenant() -> AsyncIterator[UUID]:
    conn = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await create_identity_user(conn, user_id, f"md45-{user_id.hex}@test.example")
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
        for table in ("country", "currency_rate", "currency", "uom_conversion", "uom"):
            await conn.execute(f"DELETE FROM masterdata.{table} WHERE tenant_id = $1", tenant_id)
        await conn.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await conn.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(conn, user_id)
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
        ) == pytest.approx(Decimal(1) / Decimal("0.92"))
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
            amount=Decimal(10),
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
            amount=Decimal(10),
            from_currency=ids["USD"],
            to_currency=ids["JPY"],
            on_date=date(2026, 3, 2),
        ) == Decimal(1496)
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
                amount=Decimal(10),
                from_currency=ids["USD"],
                to_currency=ids["EUR"],
                on_date=date(2026, 3, 2),
            )
    finally:
        await conn.close()


async def test_service_reads_active_currency_rules_by_code_in_one_call(tenant: UUID) -> None:
    """``active_currencies`` batches codes, upper-cases keys and drops inactive ones."""
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        await conn.execute(
            "UPDATE masterdata.currency SET active = false WHERE tenant_id = $1 AND code = 'GBP'",
            tenant,
        )
        rules = await CurrencyService().active_currencies(
            conn, tenant_id=tenant, codes=["usd", "JPY", "GBP", "XXX", ""]
        )
        assert set(rules) == {"USD", "JPY"}
        assert rules["USD"].decimal_places == 2
        assert rules["JPY"].decimal_places == 0
        assert rules["USD"].rounding == "half_up"
        assert await CurrencyService().active_currencies(conn, tenant_id=tenant, codes=[]) == {}
    finally:
        await conn.close()


async def test_service_quotes_by_code_direct_then_inverse(tenant: UUID) -> None:
    """``quote`` prefers the stored direction and inverts the other one."""
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        ids = await _ids(conn, tenant)
        await conn.execute(
            "INSERT INTO masterdata.currency_rate (tenant_id, name, from_currency,"
            " to_currency, rate_date, rate) VALUES ($1, 'FX-Q', $2, $3, $4, $5)",
            tenant,
            ids["USD"],
            ids["EUR"],
            date(2026, 1, 1),
            Decimal("0.80"),
        )
        service = CurrencyService()
        on = date(2026, 3, 1)
        assert await service.quote(
            conn, tenant_id=tenant, from_code="USD", to_code="EUR", on_date=on
        ) == Decimal("0.80")
        assert await service.quote(
            conn, tenant_id=tenant, from_code="eur", to_code="usd", on_date=on
        ) == Decimal(1) / Decimal("0.80")
        assert (
            await service.quote(
                conn, tenant_id=tenant, from_code="USD", to_code="EUR", on_date=date(2025, 1, 1)
            )
            is None
        )
        assert (
            await service.quote(conn, tenant_id=tenant, from_code="JPY", to_code="JPY", on_date=on)
            == 1
        )
    finally:
        await conn.close()
