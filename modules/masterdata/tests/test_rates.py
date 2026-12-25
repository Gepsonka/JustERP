"""Storing rates for other modules: nothing of a person's is overwritten."""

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
from erp_masterdata.fixtures import ensure_fixtures
from erp_masterdata.money import CurrencyService

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
MONDAY, TUESDAY = date(2026, 12, 21), date(2026, 12, 22)

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def connection() -> AsyncIterator[asyncpg.Connection]:
    opened = await asyncpg.connect(ADMIN_DSN)
    try:
        yield opened
    finally:
        await opened.close()
        await close_pool()


@pytest_asyncio.fixture
async def tenant_id(connection: asyncpg.Connection) -> AsyncIterator[UUID]:
    tenant = uuid.uuid4()
    await connection.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Rates', $2)",
        tenant,
        f"md95-{tenant.hex[:12]}",
    )
    try:
        await ensure_fixtures(connection, tenant_id=tenant)
        yield tenant
    finally:
        for table in ("currency_rate", "country", "currency", "uom_conversion", "uom"):
            await connection.execute(
                f"DELETE FROM masterdata.{table} WHERE tenant_id = $1",  # noqa: S608 fixed names
                tenant,
            )
        await connection.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant)
        await connection.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant)
        await connection.execute("DELETE FROM core.tenant WHERE id = $1", tenant)


async def test_a_rate_is_only_replaced_as_it_was_read(
    connection: asyncpg.Connection, tenant_id: UUID
) -> None:
    service = CurrencyService()
    ids = await service.currency_ids(connection, tenant_id=tenant_id)
    pair = {"from_currency": ids["EUR"], "to_currency": ids["HUF"], "on_date": MONDAY}

    async def save(rate: str, **values: object) -> object:
        return await service.save_rate(
            connection,
            tenant_id=tenant_id,
            rate=Decimal(rate),
            source="Bank",
            **pair,  # type: ignore[arg-type]
            **values,  # type: ignore[arg-type]
        )

    await save("366.06")
    assert await save("1") is None  # the day has a rate already

    (first,) = await service.stored_rates(
        connection, tenant_id=tenant_id, currency=ids["HUF"], since=MONDAY, until=MONDAY
    )
    assert (first.rate, first.source) == (Decimal("366.06"), "Bank")
    assert await save("366.10", replaces=first) is not None
    assert await save("2", replaces=first) is None  # changed since it was read
    assert not await service.remove_rate(connection, tenant_id=tenant_id, stored=first)

    (second,) = await service.stored_rates(
        connection, tenant_id=tenant_id, currency=ids["EUR"], since=MONDAY, until=TUESDAY
    )
    assert (second.rate, second.version) == (Decimal("366.10"), first.version + 1)
    assert await service.remove_rate(connection, tenant_id=tenant_id, stored=second)
    assert await save("366.20") is not None  # a deleted rate is out of the way


async def test_currency_ids_leave_out_inactive_ones(
    connection: asyncpg.Connection, tenant_id: UUID
) -> None:
    await connection.execute(
        "UPDATE masterdata.currency SET active = false WHERE tenant_id = $1 AND code = 'CHF'",
        tenant_id,
    )
    ids = await CurrencyService().currency_ids(connection, tenant_id=tenant_id)
    assert "EUR" in ids
    assert "CHF" not in ids
