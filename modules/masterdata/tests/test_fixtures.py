"""Fixture seeding tests (issue #45).

``load_fixture_data`` is pure: it pins the shipped ISO content.
``ensure_fixtures`` runs against the real tables: it seeds every table,
is idempotent, and never clobbers tenant edits.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.modules.activation import EnablePlan
from erp_core.modules.lifecycle import apply_enable_plan
from erp_masterdata import module as masterdata_module
from erp_masterdata.fixtures import ensure_fixtures, load_fixture_data

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


def test_fixture_data_shape() -> None:
    data = load_fixture_data()
    assert len(data["currencies"]) >= 160
    assert len(data["countries"]) >= 240
    assert len(data["units"]) == 13
    assert len(data["conversions"]) == 7
    codes = [row["code"] for row in data["currencies"]]
    assert len(codes) == len(set(codes))
    for must in ("USD", "EUR", "JPY", "GBP", "BHD"):
        assert must in codes
    places = {row["code"]: row["decimal_places"] for row in data["currencies"]}
    assert places["JPY"] == 0
    assert places["BHD"] == 3
    assert places["EUR"] == 2
    alpha2 = [row["alpha2"] for row in data["countries"]]
    assert len(alpha2) == len(set(alpha2))
    by_country = {row["alpha2"]: row for row in data["countries"]}
    assert by_country["US"]["currency"] == "USD"
    assert by_country["DE"]["currency"] == "EUR"
    assert by_country["JP"]["currency"] == "JPY"
    assert by_country["AQ"]["currency"] is None
    symbols = [row["symbol"] for row in data["units"]]
    assert len(symbols) == len(set(symbols))
    assert {"kg", "g", "t", "l", "ml", "m", "cm", "km", "pc", "dz"} <= set(symbols)


@pytest_asyncio.fixture
async def tenant() -> AsyncIterator[tuple[asyncpg.Connection, UUID, UUID]]:
    conn = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await conn.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            user_id,
            f"fix45-{user_id.hex}@test.example",
        )
        await conn.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            f"Fixtures45 {tenant_id.hex[:12]}",
            f"fix45-{tenant_id.hex[:12]}",
        )
        await conn.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
        yield conn, tenant_id, user_id
    finally:
        for table in ("currency_rate", "currency", "uom_conversion", "uom", "country"):
            await conn.execute(f"DELETE FROM masterdata.{table} WHERE tenant_id = $1", tenant_id)
        await conn.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await conn.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await conn.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        await conn.close()
        await close_pool()


async def test_ensure_fixtures_seeds_everything(
    tenant: tuple[asyncpg.Connection, UUID, UUID],
) -> None:
    conn, tenant_id, user_id = tenant
    inserted = await ensure_fixtures(conn, tenant_id=tenant_id, user_id=user_id)
    assert inserted["currency"] >= 160
    assert inserted["country"] >= 240
    assert inserted["uom"] == 13
    assert inserted["uom_conversion"] == 7
    usd = await conn.fetchrow(
        "select code, currency_name, symbol, decimal_places, rounding"
        " from masterdata.currency where tenant_id = $1 and code = 'USD'",
        tenant_id,
    )
    assert usd is not None
    assert usd["currency_name"] == "US Dollar"
    assert usd["symbol"] == "$"
    assert usd["decimal_places"] == 2
    assert usd["rounding"] == "half_up"
    assert (
        await conn.fetchval(
            "select decimal_places from masterdata.currency where tenant_id = $1 and code = 'JPY'",
            tenant_id,
        )
        == 0
    )
    germany = await conn.fetchrow(
        "select alpha2, alpha3, country_name, numeric_code, calling_code, currency"
        " from masterdata.country where tenant_id = $1 and alpha2 = 'DE'",
        tenant_id,
    )
    assert germany is not None
    assert (germany["alpha3"], germany["country_name"]) == ("DEU", "Germany")
    assert (germany["numeric_code"], germany["calling_code"]) == ("276", "+49")
    assert UUID(str(germany["currency"])) == await conn.fetchval(
        "select id from masterdata.currency where tenant_id = $1 and code = 'EUR'",
        tenant_id,
    )
    kilo = await conn.fetchrow(
        "select symbol, uom_name, category from masterdata.uom"
        " where tenant_id = $1 and symbol = 'kg'",
        tenant_id,
    )
    assert kilo is not None
    assert (kilo["uom_name"], kilo["category"]) == ("Kilogram", "Mass")


async def test_ensure_fixtures_is_idempotent(
    tenant: tuple[asyncpg.Connection, UUID, UUID],
) -> None:
    conn, tenant_id, user_id = tenant
    first = await ensure_fixtures(conn, tenant_id=tenant_id, user_id=user_id)
    assert sum(first.values()) > 0
    second = await ensure_fixtures(conn, tenant_id=tenant_id, user_id=user_id)
    assert second == {"currency": 0, "uom": 0, "country": 0, "uom_conversion": 0}
    assert (
        await conn.fetchval(
            "select count(*) from masterdata.currency where tenant_id = $1", tenant_id
        )
        == first["currency"]
    )


async def test_ensure_fixtures_keeps_tenant_edits(
    tenant: tuple[asyncpg.Connection, UUID, UUID],
) -> None:
    conn, tenant_id, user_id = tenant
    await ensure_fixtures(conn, tenant_id=tenant_id, user_id=user_id)
    await conn.execute(
        "update masterdata.currency set currency_name = 'Local dollar', active = false"
        " where tenant_id = $1 and code = 'USD'",
        tenant_id,
    )
    await ensure_fixtures(conn, tenant_id=tenant_id, user_id=user_id)
    row = await conn.fetchrow(
        "select currency_name, active from masterdata.currency"
        " where tenant_id = $1 and code = 'USD'",
        tenant_id,
    )
    assert row is not None
    assert (row["currency_name"], row["active"]) == ("Local dollar", False)


async def test_enabling_the_module_seeds_the_tenant_through_on_install(
    tenant: tuple[asyncpg.Connection, UUID, UUID],
) -> None:
    """The activation service runs on_install: USD, EUR, units and countries appear, once."""
    conn, tenant_id, _ = tenant
    plan = EnablePlan(to_enable=("masterdata",), already_enabled=())
    modules = {"masterdata": masterdata_module}

    outcome = await apply_enable_plan(conn, tenant_id=tenant_id, plan=plan, modules=modules)

    assert outcome.installed_first_time == ("masterdata",)
    codes = {
        row["code"]
        for row in await conn.fetch(
            "select code from masterdata.currency where tenant_id = $1", tenant_id
        )
    }
    assert {"USD", "EUR", "JPY"} <= codes
    assert (
        await conn.fetchval("select count(*) from masterdata.uom where tenant_id = $1", tenant_id)
        == 13
    )
    assert (
        await conn.fetchval(
            "select count(*) from masterdata.country where tenant_id = $1", tenant_id
        )
        >= 240
    )

    # Enabling again changes nothing: no second install, no duplicate rows.
    before = await conn.fetchval(
        "select count(*) from masterdata.currency where tenant_id = $1", tenant_id
    )
    again = await apply_enable_plan(conn, tenant_id=tenant_id, plan=plan, modules=modules)
    assert again.installed_first_time == ()
    assert (
        await conn.fetchval(
            "select count(*) from masterdata.currency where tenant_id = $1", tenant_id
        )
        == before
    )
