"""Kernel country pack seam tests (issue #64): contract, registry, selection."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core.countries import (
    CountryDefaults,
    CountryPack,
    CountryPackContractError,
    assert_country_pack_contract,
    country_pack_feature,
    country_pack_for_tenant,
    country_pack_service_name,
    normalize_country_code,
    registered_country_packs,
    resolve_country_pack,
)
from erp_core.modules.manifest import ModuleManifest
from erp_core.services import ServiceRegistry


class FakePack:
    """A minimal pack with a valid contract (test-only country code ZZ)."""

    code = "ZZ"

    def __init__(self, code: str = "ZZ", **overrides: Any) -> None:
        self.code = code
        defaults = CountryDefaults(
            code=code,
            name="Testland",
            language="en",
            locale="en-ZZ",
            currency="EUR",
            postal_code_pattern=r"^\d{4}$",
            phone_pattern=r"^\+\d{6,15}$",
            tax_id_pattern=r"^[A-Z]{2}\d{6}$",
            default_tax_provider="test",
        )
        self.defaults = replace(defaults, **overrides)

    def validate_tax_id(self, value: str) -> bool:
        return bool(value.strip())

    def validate_postal_code(self, value: str) -> bool:
        return value.strip().isdigit() and len(value.strip()) == 4

    def validate_phone(self, value: str) -> bool:
        return value.strip().startswith("+")


def _registry(*packs: CountryPack) -> ServiceRegistry:
    services = ServiceRegistry()
    services.register_module("packs")
    for index, pack in enumerate(packs):
        services.provide(
            country_pack_service_name(pack.code),
            pack,
            module=f"pack{index}",
            protocol=CountryPack,
        )
    services.freeze()
    return services


def test_contract_helper_accepts_a_valid_pack() -> None:
    pack = assert_country_pack_contract(FakePack())
    assert pack.code == "ZZ"


def test_contract_helper_rejects_bad_shapes() -> None:
    with pytest.raises(CountryPackContractError, match="alpha-2"):
        assert_country_pack_contract(FakePack(code="ZZZ"))
    with pytest.raises(CountryPackContractError, match="currency"):
        assert_country_pack_contract(FakePack(currency="EURO"))
    with pytest.raises(CountryPackContractError, match="first_weekday"):
        assert_country_pack_contract(FakePack(first_weekday=7))
    with pytest.raises(CountryPackContractError, match="pattern"):
        assert_country_pack_contract(FakePack(postal_code_pattern="["))


def test_registry_resolves_two_packs_and_unknown() -> None:
    zz = FakePack()
    aa = FakePack(code="AA", locale="en-AA")
    services = _registry(zz, aa)
    assert resolve_country_pack(services, "zz") is zz
    assert resolve_country_pack(services, "ZZ") is zz
    assert resolve_country_pack(services, "xx") is None
    assert [pack.code for pack in registered_country_packs(services)] == ["AA", "ZZ"]
    assert country_pack_feature("hu") == "country.pack.hu"


def test_registry_skips_a_pack_whose_properties_raise() -> None:
    class Broken:
        @property
        def code(self) -> str:
            raise RuntimeError("boom")

    services = ServiceRegistry()
    services.provide("country.pack.bb", Broken(), module="broken")
    services.provide("country.pack.zz", FakePack(), module="good", protocol=CountryPack)
    services.freeze()
    assert [pack.code for pack in registered_country_packs(services)] == ["ZZ"]
    assert resolve_country_pack(services, "BB") is None


def test_country_code_normalization() -> None:
    assert normalize_country_code(" hu ") == "HU"
    assert normalize_country_code("H") == ""
    assert normalize_country_code(None) == ""
    assert country_pack_service_name("hu") == "country.pack.hu"


@pytest.mark.asyncio
async def test_company_country_selects_the_pack() -> None:
    class Connection:
        def __init__(self, country: str | None) -> None:
            self.country = country

        async def fetchval(self, query: str, tenant_id: UUID) -> str | None:
            assert "core.company" in query
            return self.country

    services = _registry(FakePack())
    tenant_id = uuid4()
    assert (
        await country_pack_for_tenant(Connection("zz"), tenant_id=tenant_id, services=services)
        is not None
    )
    assert (
        await country_pack_for_tenant(Connection("xx"), tenant_id=tenant_id, services=services)
        is None
    )
    assert (
        await country_pack_for_tenant(Connection(None), tenant_id=tenant_id, services=services)
        is None
    )


def test_module_manifest_accepts_a_country_pack_feature() -> None:
    manifest = ModuleManifest(name="pack", version="1.0.0", provides_features=("country.pack.zz",))
    assert manifest.provides_features == ("country.pack.zz",)


@pytest.mark.asyncio
async def test_company_validation_fills_pack_defaults_but_never_overrides() -> None:
    from erp_core import errors
    from erp_core.kernel.validation import validate_company

    services = _registry(FakePack())
    filled: dict[str, Any] = {"country": "zz"}
    await validate_company(filled, services=services)
    assert filled == {"country": "ZZ", "language": "en", "currency": "EUR"}
    explicit: dict[str, Any] = {"country": "ZZ", "language": "de", "currency": "USD"}
    await validate_company(explicit, services=services)
    assert explicit == {"country": "ZZ", "language": "de", "currency": "USD"}
    with pytest.raises(errors.ValidationError) as country:
        await validate_company({"country": "Z"}, services=services)
    assert country.value.field_errors[0]["field"] == "country"
    with pytest.raises(errors.ValidationError) as currency:
        await validate_company({"country": "ZZ", "currency": "US"}, services=services)
    assert currency.value.field_errors[0]["field"] == "currency"
    with pytest.raises(errors.ValidationError) as language:
        await validate_company({"country": "ZZ", "language": "xx"}, services=services)
    assert language.value.field_errors[0]["field"] == "language"
