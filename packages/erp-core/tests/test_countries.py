"""Kernel country pack seam tests (issue #64): contract, registry, selection."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from erp_core.countries import (
    COMPANY_DETAIL_LIMITS,
    CountryDefaults,
    CountryPack,
    CountryPackContractError,
    assert_country_pack_contract,
    company_hints,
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
            tax_id_pattern=r"^[A-Z]{2}\d{6}$",
            default_tax_provider="test",
        )
        self.defaults = replace(defaults, **overrides)

    def validate_tax_id(self, value: str) -> bool:
        return bool(value.strip())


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


@pytest.mark.parametrize(
    ("pack", "message"),
    [
        (FakePack(code="ZZZ"), "alpha-2"),
        (FakePack(code="zz"), "uppercase"),
        (FakePack(language="xx"), "not supported"),
        (FakePack(locale="not a locale"), "not a CLDR locale"),
        (FakePack(currency="EURO"), "currency"),
        (FakePack(tax_id_pattern="["), "pattern"),
        (FakePack(default_tax_provider="HU!"), "default_tax_provider"),
        (FakePack(name=""), "defaults.name"),
        (FakePack(tax_id_label=""), "tax_id_label"),
    ],
)
def test_contract_helper_rejects_each_rule(pack: CountryPack, message: str) -> None:
    with pytest.raises(CountryPackContractError, match=message):
        assert_country_pack_contract(pack)


def test_contract_helper_rejects_code_mismatch_and_bad_validators() -> None:
    class Mismatch(FakePack):
        def __init__(self) -> None:
            super().__init__()
            self.code = "AA"

    class NotCallable(FakePack):
        validate_tax_id = None  # type: ignore[assignment]

    class NotBool(FakePack):
        def validate_tax_id(self, value: str) -> bool:
            return value  # type: ignore[return-value]

    class Unstable(FakePack):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def validate_tax_id(self, value: str) -> bool:
            self.calls += 1
            return self.calls % 2 == 0

    for pack in (Mismatch(), NotCallable(), NotBool(), Unstable()):
        with pytest.raises(CountryPackContractError):
            assert_country_pack_contract(cast("CountryPack", pack))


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

    class BrokenDefaults(FakePack):
        def __init__(self) -> None:
            self.code = "CC"

        @property
        def defaults(self) -> CountryDefaults:  # type: ignore[override]
            raise RuntimeError("boom defaults")

    services = ServiceRegistry()
    services.provide("country.pack.bb", Broken(), module="broken")
    services.provide("country.pack.cc", BrokenDefaults(), module="broken-defaults")
    services.provide("country.pack.zz", FakePack(), module="good", protocol=CountryPack)
    services.freeze()
    assert [pack.code for pack in registered_country_packs(services)] == ["ZZ"]
    assert resolve_country_pack(services, "BB") is None
    assert resolve_country_pack(services, "CC") is None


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

        async def fetchrow(self, query: str, tenant_id: UUID) -> dict[str, str | None] | None:
            assert "core.company" in query
            if self.country is None:
                return None
            return {"country": self.country, "language": "hu"}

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
    # A pack has no opinion on the time zone: a country may have several.
    assert filled == {"country": "ZZ", "language": "en", "currency": "EUR", "time_zone": None}
    explicit: dict[str, Any] = {
        "country": "ZZ",
        "language": "de",
        "currency": "USD",
        "time_zone": " Europe/Berlin ",
    }
    await validate_company(explicit, services=services)
    assert explicit == {
        "country": "ZZ",
        "language": "de",
        "currency": "USD",
        "time_zone": "Europe/Berlin",
    }
    with pytest.raises(errors.ValidationError) as country:
        await validate_company({"country": "Z"}, services=services)
    assert country.value.field_errors[0]["field"] == "country"
    with pytest.raises(errors.ValidationError) as currency:
        await validate_company({"country": "ZZ", "currency": "US"}, services=services)
    assert currency.value.field_errors[0]["field"] == "currency"
    with pytest.raises(errors.ValidationError) as language:
        await validate_company({"country": "ZZ", "language": "xx"}, services=services)
    assert language.value.field_errors[0]["field"] == "language"
    with pytest.raises(errors.ValidationError) as time_zone:
        await validate_company({"country": "ZZ", "time_zone": "Berlin"}, services=services)
    assert time_zone.value.field_errors[0]["field"] == "time_zone"


@pytest.mark.asyncio
async def test_company_details_are_trimmed_and_limited() -> None:
    from erp_core import errors
    from erp_core.kernel.validation import validate_company

    company: dict[str, Any] = {"city": "  Budapest ", "phone": "  ", "tax_id": "1" * 50}
    await validate_company(company, services=_registry())
    assert {name: company[name] for name in ("city", "phone", "tax_id")} == {
        "city": "Budapest",
        "phone": None,
        "tax_id": "1" * 50,
    }
    for name, limit in COMPANY_DETAIL_LIMITS.items():
        with pytest.raises(errors.ValidationError) as refused:
            await validate_company({name: "x" * (limit + 1)}, services=_registry())
        assert refused.value.field_errors[0]["field"] == name
        assert refused.value.field_errors[0]["code"] == "too_long"


class _PackFeatures:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed

    async def available(self, feature: str) -> bool:
        return self.allowed and feature == "country.pack.zz"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("changes", "pack_on", "codes"),
    [
        ({}, True, []),
        ({"city": None}, True, ["company.hint.address_missing"]),
        ({"country": None}, True, ["company.hint.address_missing"]),
        ({"tax_id": None}, True, ["company.hint.tax_id_missing_example"]),
        ({"tax_id": "wrong"}, True, ["company.hint.tax_id_shape"]),
        # Without the pack nobody knows the shape.
        ({"tax_id": "wrong"}, False, []),
        ({"tax_id": None}, False, ["company.hint.tax_id_missing"]),
    ],
)
async def test_company_hints(changes: dict[str, Any], pack_on: bool, codes: list[str]) -> None:
    class StrictPack(FakePack):
        def validate_tax_id(self, value: str) -> bool:
            return value == "ZZ123456"

    company = {
        "address_line1": "Main street 1",
        "city": "Town",
        "country": "ZZ",
        "tax_id": "ZZ123456",
    } | changes
    services = _registry(StrictPack(tax_id_label="ZZ number", tax_id_hint="ZZ123456"))

    hints = await company_hints(company, services=services, features=_PackFeatures(pack_on))

    assert [hint.code for hint in hints] == codes


@pytest.mark.asyncio
async def test_no_company_is_a_hint_too() -> None:
    hints = await company_hints(None, services=None, features=_PackFeatures(True))
    assert [hint.code for hint in hints] == ["company.hint.no_company"]


@pytest.mark.asyncio
async def test_country_pack_for_tenant_gates_on_features_for_two_tenants() -> None:
    class Features:
        def __init__(self, allowed: bool) -> None:
            self.allowed = allowed

        async def available(self, feature: str) -> bool:
            return self.allowed and feature == "country.pack.zz"

    class Connection:
        def __init__(self, country: str) -> None:
            self.country = country

        async def fetchrow(self, query: str, tenant_id: UUID) -> dict[str, str | None]:
            return {"country": self.country, "language": None}

    services = _registry(FakePack())
    enabled = uuid4()
    disabled = uuid4()
    assert (
        await country_pack_for_tenant(
            Connection("zz"), tenant_id=enabled, services=services, features=Features(True)
        )
        is not None
    )
    assert (
        await country_pack_for_tenant(
            Connection("zz"), tenant_id=disabled, services=services, features=Features(False)
        )
        is None
    )


@pytest.mark.asyncio
async def test_minimal_boot_registers_no_country_pack_or_hook() -> None:
    from erp_core.modules.registration import register_modules

    result = await register_modules({})
    assert not [name for name in result.services.names() if name.startswith("country.pack.")]
    assert not [name for name in result.services.names() if name.startswith("tax.provider.")]
    assert result.hooks.entities == []
    assert "country.pack.hu" not in result.features.features()
