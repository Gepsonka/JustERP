"""API tests for the kernel country pack catalog (issue #64).

Covers the route shape, tenant availability, the Company selection,
unknown country 404s and a broken pack not hiding healthy ones. The packs
are test doubles: the kernel route only knows the protocol, and a minimal
deployment registers none.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.registries import EngineRegistries
from erp_core.controllers import ControllerRegistry
from erp_core.countries import CountryDefaults, CountryPack, country_pack_feature
from erp_core.deps import RequestContext, get_request_context
from erp_core.hooks import HookRegistry
from erp_core.modules.features import FeatureRegistry
from erp_core.modules.manifest import ModuleManifest
from erp_core.services import ServiceRegistry
from fastapi import FastAPI
from test_customization import _make_member

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    from erp_core.db import close_pool

    yield
    await close_pool()


class FakePack:
    def __init__(self, code: str, currency: str = "EUR") -> None:
        self.code = code
        self.defaults = CountryDefaults(
            code=code,
            name=f"Country {code}",
            language="en",
            locale=f"en-{code}",
            currency=currency,
            tax_id_pattern=r"^[A-Z]{2}\d{6}$",
            default_tax_provider="fake",
        )

    def validate_tax_id(self, value: str) -> bool:
        return bool(value.strip())

    def validate_postal_code(self, value: str) -> bool:
        return value.strip().isdigit() and len(value.strip()) == 4

    def validate_phone(self, value: str) -> bool:
        return value.strip().startswith("+")


def _registries(*packs: CountryPack, broken: object | None = None) -> EngineRegistries:
    services = ServiceRegistry()
    features = FeatureRegistry()
    services.register_module("packs")
    features.provide("country.pack.zz", module="packs")
    # AA's feature belongs to a module this tenant never enabled: the pack
    # stays visible but unavailable, like a disabled tax provider.
    features.provide("country.pack.aa", module="other")
    for pack in packs:
        services.provide(
            f"country.pack.{pack.code.lower()}",
            pack,
            module="packs",
            protocol=CountryPack,
        )
    if broken is not None:
        services.provide("country.pack.bb", broken, module="packs")
    services.freeze()
    features.freeze()
    return EngineRegistries(
        controllers=ControllerRegistry(),
        hooks=HookRegistry(),
        services=services,
        features=features,
        manifests={"packs": ModuleManifest(name="packs", version="1.0.0")},
    )


def _ctx_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(
    member: dict[str, UUID],
    registries: EngineRegistries,
    roles: tuple[str, ...] = ("Tenant Admin",),
) -> FastAPI:
    app = create_app()
    app.state.engine_registries = registries

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "countries")
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'packs', 'enabled') ON CONFLICT DO NOTHING",
        member["tenant_id"],
    )
    try:
        yield {**member, "admin": admin}
    finally:
        try:
            await admin.execute(
                "DELETE FROM core.company WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", member["tenant_id"])
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", member["tenant_id"])
        finally:
            await admin.execute("DELETE FROM auth.users WHERE id = $1", member["user_id"])
            await admin.close()


async def _add_company(admin: asyncpg.Connection, member: dict[str, Any], country: str) -> None:
    await admin.execute(
        "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
        " VALUES ($1, $2, $3, $4, $5)",
        uuid.uuid4(),
        member["tenant_id"],
        "COMP-00001",
        "Acme Kft",
        country,
    )


async def test_empty_build_lists_nothing(seed: dict[str, Any]) -> None:
    app = _app_for(seed, _registries())
    response = await _request(app, "GET", "/api/v1/countries")
    assert response.status_code == 200, response.text
    assert response.json() == {"countries": [], "selected": None, "selected_pack": None}


async def test_lists_packs_and_marks_tenant_availability(seed: dict[str, Any]) -> None:
    app = _app_for(seed, _registries(FakePack("ZZ"), FakePack("AA", currency="USD")))
    await _add_company(seed["admin"], seed, "ZZ")
    response = await _request(app, "GET", "/api/v1/countries")
    assert response.status_code == 200, response.text
    body = response.json()
    countries = {item["defaults"]["code"]: item for item in body["countries"]}
    assert set(countries) == {"AA", "ZZ"}
    assert countries["ZZ"]["available"] is True
    assert countries["ZZ"]["defaults"]["currency"] == "EUR"
    assert countries["ZZ"]["defaults"]["default_tax_provider"] == "fake"
    assert countries["AA"]["available"] is False
    assert body["selected"] == "ZZ"
    assert body["selected_pack"]["defaults"]["code"] == "ZZ"


async def test_unknown_country_is_404_and_one_pack_route(seed: dict[str, Any]) -> None:
    app = _app_for(seed, _registries(FakePack("ZZ")))
    missing = await _request(app, "GET", "/api/v1/countries/xx")
    assert missing.status_code == 404, missing.text
    found = await _request(app, "GET", "/api/v1/countries/zz")
    assert found.status_code == 200, found.text
    assert found.json()["country"]["defaults"]["code"] == "ZZ"
    assert found.json()["selected"] is False


async def test_any_signed_in_role_may_read_the_catalog(seed: dict[str, Any]) -> None:
    app = _app_for(seed, _registries(FakePack("ZZ")), roles=("Sales User",))
    response = await _request(app, "GET", "/api/v1/countries")
    assert response.status_code == 200, response.text
    assert [item["defaults"]["code"] for item in response.json()["countries"]] == ["ZZ"]


async def test_broken_pack_does_not_hide_healthy_ones(seed: dict[str, Any]) -> None:
    class Broken:
        @property
        def code(self) -> str:
            raise RuntimeError("boom")

    app = _app_for(seed, _registries(FakePack("ZZ"), broken=Broken()))
    response = await _request(app, "GET", "/api/v1/countries")
    assert response.status_code == 200, response.text
    assert [item["defaults"]["code"] for item in response.json()["countries"]] == ["ZZ"]


def test_feature_name_matches_pack_code() -> None:
    assert country_pack_feature("zz") == "country.pack.zz"


async def test_disabled_module_and_soft_deleted_company_are_not_selected(
    seed: dict[str, Any],
) -> None:
    app = _app_for(seed, _registries(FakePack("ZZ")))
    await _add_company(seed["admin"], seed, "ZZ")
    await seed["admin"].execute(
        "UPDATE meta.tenant_module SET state = 'disabled'"
        " WHERE tenant_id = $1 AND module = 'packs'",
        seed["tenant_id"],
    )
    disabled = await _request(app, "GET", "/api/v1/countries")
    assert disabled.status_code == 200, disabled.text
    zz = next(item for item in disabled.json()["countries"] if item["defaults"]["code"] == "ZZ")
    assert zz["available"] is False
    assert disabled.json()["selected"] == "ZZ"
    # A soft-deleted company must not select a country.
    await seed["admin"].execute(
        "UPDATE core.company SET deleted_at = now() WHERE tenant_id = $1",
        seed["tenant_id"],
    )
    gone = await _request(app, "GET", "/api/v1/countries")
    assert gone.json()["selected"] is None
    assert gone.json()["selected_pack"] is None


async def test_selected_flag_is_per_pack(seed: dict[str, Any]) -> None:
    app = _app_for(seed, _registries(FakePack("ZZ"), FakePack("AA")))
    await _add_company(seed["admin"], seed, "ZZ")
    selected = await _request(app, "GET", "/api/v1/countries/zz")
    other = await _request(app, "GET", "/api/v1/countries/aa")
    assert selected.json()["selected"] is True
    assert other.json()["selected"] is False
