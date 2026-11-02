"""Master data generic-API tests (issue #45).

End-to-end coverage of the metadata-driven ``/api/v1/resource`` routes
for the installed ``justerp-module-masterdata`` package: creates flow
through the naming series, codes normalize to uppercase, cross-category
conversions are rejected, permissions gate writes, and rows never cross
tenant boundaries. Needs the branch database with ``erp modules
install masterdata`` done; the module CI job deselects these
(``-m "not db"``) and the db job runs them.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_masterdata.money import CURRENCY_SERVICE, CurrencyService
from erp_masterdata.uom import UOM_SERVICE, UomService
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

TABLES = ("currency_rate", "currency", "uom_conversion", "uom", "country")


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"md45-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Masterdata45 {tag}",
        f"m45-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"md45-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
        uuid.uuid4(),
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def tenants() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = shop["tenant_id"]
    reader = await _add_user(admin, tenant_id, "reader", "All")
    other = await _make_member(admin, "other", ["Tenant Admin"])
    for tenant in (tenant_id, other["tenant_id"]):
        for module in ("core", "masterdata"):
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant,
                module,
            )
    try:
        yield {
            "tenant_id": tenant_id,
            "admin": shop,
            "reader": reader,
            "other": other,
        }
    finally:
        try:
            for tenant in (tenant_id, other["tenant_id"]):
                for table in TABLES:
                    await admin.execute(
                        f"DELETE FROM masterdata.{table} WHERE tenant_id = $1", tenant
                    )
                await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant)
            for member in (shop, reader, other):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            for tenant in (tenant_id, other["tenant_id"]):
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant)
            for member in (shop, reader, other):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", member["user_id"])
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _create_currency(
    app: FastAPI, code: str, currency_name: str = "Test Dollar"
) -> dict[str, Any]:
    response = await _request(
        app,
        "POST",
        "/api/v1/resource/masterdata.Currency",
        json={"code": code, "currency_name": currency_name},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_currency_create_normalizes_code_and_allocates_name(
    tenants: dict[str, Any],
) -> None:
    app = _app_for(tenants["admin"], ("Tenant Admin",))
    body = await _create_currency(app, "usd", "US Dollar")

    assert body["code"] == "USD"
    assert body["currency_name"] == "US Dollar"
    assert body["name"].startswith("CURR-")
    assert body["decimal_places"] == 2
    assert body["rounding"] == "half_up"
    assert body["active"] is True


async def test_currency_code_format_rejected(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["admin"], ("Tenant Admin",))
    response = await _request(
        app,
        "POST",
        "/api/v1/resource/masterdata.Currency",
        json={"code": "US1", "currency_name": "Bad"},
    )
    assert response.status_code == 400


async def test_rate_create_and_list(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["admin"], ("Tenant Admin",))
    usd = await _create_currency(app, "USD")
    eur = await _create_currency(app, "EUR", "Euro")

    response = await _request(
        app,
        "POST",
        "/api/v1/resource/masterdata.CurrencyRate",
        json={
            "from_currency": usd["id"],
            "to_currency": eur["id"],
            "rate_date": "2026-03-01",
            "rate": "0.90",
            "source": "ECB",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["name"].startswith(f"FX-{date.today().year}-")

    listing = await _request(app, "GET", "/api/v1/resource/masterdata.CurrencyRate")
    assert listing.status_code == 200, listing.text
    assert len(listing.json()["items"]) == 1


async def test_conversion_cross_category_rejected(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["admin"], ("Tenant Admin",))
    kilo = (
        await _request(
            app,
            "POST",
            "/api/v1/resource/masterdata.Uom",
            json={"uom_name": "Kilogram", "symbol": "kg", "category": "Mass"},
        )
    ).json()
    metre = (
        await _request(
            app,
            "POST",
            "/api/v1/resource/masterdata.Uom",
            json={"uom_name": "Metre", "symbol": "m", "category": "Length"},
        )
    ).json()

    response = await _request(
        app,
        "POST",
        "/api/v1/resource/masterdata.UomConversion",
        json={"from_uom": kilo["id"], "to_uom": metre["id"], "factor": "1"},
    )
    assert response.status_code == 400, response.text
    assert "same category" in response.text


async def test_rows_never_cross_tenants(tenants: dict[str, Any]) -> None:
    mine = _app_for(tenants["admin"], ("Tenant Admin",))
    theirs = _app_for(tenants["other"], ("Tenant Admin",))
    created = await _create_currency(mine, "USD")

    listing = await _request(theirs, "GET", "/api/v1/resource/masterdata.Currency")
    assert listing.status_code == 200, listing.text
    assert len(listing.json()["items"]) == 0

    fetched = await _request(theirs, "GET", f"/api/v1/resource/masterdata.Currency/{created['id']}")
    assert fetched.status_code == 404


async def test_write_needs_grant_read_is_open(tenants: dict[str, Any]) -> None:
    admin_app = _app_for(tenants["admin"], ("Tenant Admin",))
    created = await _create_currency(admin_app, "CHF", "Swiss Franc")

    reader_app = _app_for(tenants["reader"], ("All",))
    listing = await _request(reader_app, "GET", "/api/v1/resource/masterdata.Currency")
    assert listing.status_code == 200, listing.text
    assert len(listing.json()["items"]) == 1

    denied = await _request(
        reader_app,
        "POST",
        "/api/v1/resource/masterdata.Currency",
        json={"code": "SEK", "currency_name": "Krona"},
    )
    assert denied.status_code == 403

    stranger = _app_for(tenants["reader"], ("Visitor",))
    missing = await _request(
        stranger, "GET", f"/api/v1/resource/masterdata.Currency/{created['id']}"
    )
    assert missing.status_code == 403


async def test_rate_patch_date_and_unrelated_field(tenants: dict[str, Any]) -> None:
    """PATCH on a date-bearing document rewrites every column (issue #277).

    The update path merges the changes over the serialized current read;
    without the shared write coercion the unchanged ``rate_date`` (and the
    ``decimal``/``link`` columns) reached asyncpg as strings (500
    ``toordinal``). A malformed date is a 400 naming the field instead.
    """
    app = _app_for(tenants["admin"], ("Tenant Admin",))
    usd = await _create_currency(app, "USD")
    eur = await _create_currency(app, "EUR", "Euro")
    response = await _request(
        app,
        "POST",
        "/api/v1/resource/masterdata.CurrencyRate",
        json={
            "from_currency": usd["id"],
            "to_currency": eur["id"],
            "rate_date": "2026-03-01",
            "rate": "0.90",
            "source": "ECB",
        },
    )
    assert response.status_code == 201, response.text
    rate = response.json()

    dated = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/masterdata.CurrencyRate/{rate['id']}",
        json={"version": rate["version"], "rate_date": "2026-03-02"},
    )
    assert dated.status_code == 200, dated.text
    assert dated.json()["rate_date"] == "2026-03-02"

    relabeled = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/masterdata.CurrencyRate/{rate['id']}",
        json={"version": dated.json()["version"], "source": "FED"},
    )
    assert relabeled.status_code == 200, relabeled.text
    assert relabeled.json()["source"] == "FED"
    assert relabeled.json()["rate_date"] == "2026-03-02"
    assert relabeled.json()["rate"] == "0.90"

    malformed = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/masterdata.CurrencyRate/{rate['id']}",
        json={"version": relabeled.json()["version"], "rate_date": "not-a-date"},
    )
    assert malformed.status_code == 400, malformed.text
    assert any(error["field"] == "rate_date" for error in malformed.json()["errors"]), (
        malformed.text
    )


def test_module_registers_named_services() -> None:
    import asyncio
    from pathlib import Path

    from erp_core.modules.manifest import load_manifest
    from erp_core.modules.registration import ModuleEntry, register_modules
    from erp_masterdata import module

    async def _run() -> None:
        root = Path(__file__).resolve().parents[3] / "modules"
        entries = {
            "masterdata": ModuleEntry(load_manifest(root / "masterdata" / "module.yaml"), module),
        }
        result = await register_modules(entries)
        assert result.order == ("masterdata",)
        assert isinstance(result.services.get(CURRENCY_SERVICE), CurrencyService)
        assert isinstance(result.services.get(UOM_SERVICE), UomService)

    asyncio.run(_run())
