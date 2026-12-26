"""Storing rates for other modules: nothing of a person's is overwritten."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.sdk import ensure_catalog_hooks
from erp_masterdata.fixtures import ensure_fixtures
from erp_masterdata.money import CurrencyService, get_rate
from erp_masterdata.rates import StoredRate

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
MONDAY, TUESDAY = date(2026, 12, 21), date(2026, 12, 22)

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def connection() -> AsyncIterator[asyncpg.Connection]:
    opened = await asyncpg.connect(ADMIN_DSN)
    try:
        # As every engine transaction does: the version rule is a kernel hook.
        await ensure_catalog_hooks(opened)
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

    async def save(rate: str, replaces: StoredRate | None = None) -> list[StoredRate]:
        new = service.new_rate(
            from_currency=ids["EUR"],
            to_currency=ids["HUF"],
            rate_date=MONDAY,
            rate=Decimal(rate),
            source="Bank",
            replaces=replaces,
        )
        return await service.save_rates(connection, tenant_id=tenant_id, rates=[new])

    (first,) = await save("366.06")
    assert await save("1") == []  # the day has a rate already
    assert [first] == await service.stored_rates(
        connection, tenant_id=tenant_id, to_currency=ids["HUF"], since=MONDAY, until=TUESDAY
    )
    (second,) = await save("366.10", first)
    assert (second.id, second.rate, second.version) == (first.id, Decimal("366.10"), 2)
    assert await save("2", first) == []  # changed since it was read

    # Waiting for the row below would be waiting for this very test.
    await connection.execute("SET lock_timeout = '2s'")
    other = await asyncpg.connect(ADMIN_DSN)
    try:
        async with other.transaction():
            await other.execute(
                "UPDATE masterdata.currency_rate SET rate = 3 WHERE id = $1", second.id
            )
            # Somebody is changing it right now: left out, not waited for.
            assert await save("4", second) == []
    finally:
        await other.close()


async def test_many_rates_get_names_of_their_own(
    connection: asyncpg.Connection, tenant_id: UUID
) -> None:
    service = CurrencyService()
    ids = await service.currency_ids(connection, tenant_id=tenant_id)
    rates = [
        service.new_rate(
            from_currency=ids[code],
            to_currency=ids["HUF"],
            rate_date=day,
            rate=Decimal(2),
            source="Bank",
        )
        for code in ("CHF", "EUR", "USD")
        for day in (MONDAY, TUESDAY)
    ]
    assert len(await service.save_rates(connection, tenant_id=tenant_id, rates=rates)) == 6
    names = await connection.fetch(
        "SELECT name FROM masterdata.currency_rate WHERE tenant_id = $1", tenant_id
    )
    assert sorted(row["name"][-5:] for row in names) == [f"0000{n}" for n in range(1, 7)]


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


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        # (stored direction, day, rate, entered by a person); wanted: EUR into HUF on the 22nd
        ([("direct", 21, "360", False)], "360"),
        ([("opposite", 21, "0.0025", False)], "400"),
        # The newer rate counts, whichever way round it is stored.
        ([("direct", 20, "360", False), ("opposite", 21, "0.0025", True)], "400"),
        ([("direct", 21, "360", False), ("opposite", 20, "0.0025", True)], "360"),
        # The same day: a person's before an automatic one, then the stored direction.
        ([("direct", 21, "360", False), ("opposite", 21, "0.0025", True)], "400"),
        ([("direct", 21, "360", True), ("opposite", 21, "0.0025", True)], "360"),
        ([("direct", 21, "360", False), ("opposite", 21, "0.0025", False)], "360"),
        # Another bank's newer rate does not stand in on a holiday ...
        ([("direct", 14, "360", False), ("opposite", 21, "0.0025", False)], "360"),
        # ... but replaces a rate nobody keeps up to date any more.
        ([("direct", 13, "360", False), ("opposite", 21, "0.0025", False)], "400"),
        # A person's rate ends with the next one, from a bank or from a person.
        ([("direct", 20, "360", True), ("opposite", 21, "0.0025", False)], "400"),
        ([("direct", 20, "360", True), ("opposite", 21, "0.0025", True)], "400"),
        # Later rates are not looked at.
        ([("direct", 21, "360", False), ("opposite", 23, "0.0025", True)], "360"),
    ],
)
async def test_which_rate_is_in_use(
    connection: asyncpg.Connection,
    tenant_id: UUID,
    rows: list[tuple[str, int, str, bool]],
    expected: str,
) -> None:
    service = CurrencyService()
    ids = await service.currency_ids(connection, tenant_id=tenant_id)
    euro, forint = ids["EUR"], ids["HUF"]
    for number, (direction, day, rate, by_person) in enumerate(rows):
        source, target = (euro, forint) if direction == "direct" else (forint, euro)
        await connection.execute(
            "INSERT INTO masterdata.currency_rate"
            " (tenant_id, name, from_currency, to_currency, rate_date, rate, modified_by)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7)",
            tenant_id,
            f"FX-T-{number}",
            source,
            target,
            date(2026, 12, day),
            Decimal(rate),
            uuid.uuid4() if by_person else None,
        )
    by_code = await service.quote(
        connection, tenant_id=tenant_id, from_code="eur", to_code="HUF", on_date=TUESDAY
    )
    by_id = await service.rate(
        connection, tenant_id=tenant_id, from_currency=euro, to_currency=forint, on_date=TUESDAY
    )
    assert by_code == by_id == Decimal(expected)


async def test_the_lookup_reads_two_index_entries(
    connection: asyncpg.Connection, tenant_id: UUID
) -> None:
    """However long the history is: every document save asks for rates."""
    ids = await CurrencyService().currency_ids(connection, tenant_id=tenant_id)
    await connection.execute(
        "INSERT INTO masterdata.currency_rate"
        " (tenant_id, name, from_currency, to_currency, rate_date, rate)"
        " SELECT $1, 'FX-H-' || n, $2, $3, DATE '2026-12-22' - n, 360"
        " FROM generate_series(0, 2999) n",
        tenant_id,
        ids["EUR"],
        ids["HUF"],
    )
    await connection.execute("ANALYZE masterdata.currency_rate")
    fetch = connection.fetch
    plans: list[str] = []

    async def explained(query: str, *args: object) -> list[asyncpg.Record]:
        plan = await fetch(f"EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) {query}", *args)
        plans.append("\n".join(row[0] for row in plan))
        rows: list[asyncpg.Record] = await fetch(query, *args)
        return rows

    probe = SimpleNamespace(fetch=explained)
    await get_rate(
        probe,
        tenant_id=tenant_id,
        from_currency=ids["EUR"],
        to_currency=ids["HUF"],
        on_date=TUESDAY,
    )
    (plan,) = plans
    assert "Seq Scan" not in plan
    assert "Sort" not in plan
    assert "rows=3000" not in plan
    assert plan.count("Index Scan") == 2
