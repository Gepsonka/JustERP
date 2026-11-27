"""Hungary country pack tests (issue #64): contract, defaults, validators."""

from __future__ import annotations

import pytest
from erp_core.countries import (
    CountryPack,
    assert_country_pack_contract,
    country_pack_feature,
    country_pack_service_name,
)
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules
from erp_tax_hu import module as tax_hu_module
from erp_tax_hu.country import HU_DEFAULTS, HungaryCountryPack, is_hungarian_tax_id


def test_pack_satisfies_the_kernel_contract() -> None:
    pack = assert_country_pack_contract(HungaryCountryPack())
    assert isinstance(pack, CountryPack)


def test_hungarian_defaults() -> None:
    assert HU_DEFAULTS.code == "HU"
    assert HU_DEFAULTS.language == "hu"
    assert HU_DEFAULTS.locale == "hu-HU"
    assert HU_DEFAULTS.currency == "HUF"
    # ISO keeps two minor units; CLDR displays forint without fillér.
    assert HU_DEFAULTS.currency_places == 2
    assert HU_DEFAULTS.display_currency_places == 0
    assert HU_DEFAULTS.first_weekday == 0
    assert HU_DEFAULTS.default_tax_provider == "hu"
    assert HU_DEFAULTS.fiscal_year_start == (1, 1)
    assert HU_DEFAULTS.tax_id_label == "Adószám"


@pytest.mark.parametrize(
    "value",
    [
        "12345674",
        "HU12345674",
        "12345674-1",
        "12345674-1-42",
        "hu 12345674-1-42",
        "12345674-5-99",
    ],
)
def test_valid_tax_ids(value: str) -> None:
    assert is_hungarian_tax_id(value)
    assert HungaryCountryPack().validate_tax_id(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "12345678",
        "12345678-1-42",
        "1234567-1-42",
        "12345674-6-42",
        "12345674-1-00",
        "12345674-1-100",
        "HU1234567",
        "XX12345674",
        "12345674-1-4a",
    ],
)
def test_invalid_tax_ids(value: str) -> None:
    assert not is_hungarian_tax_id(value)
    assert not HungaryCountryPack().validate_tax_id(value)


@pytest.mark.parametrize("value", ["1011", "1051", "9024"])
def test_valid_postal_codes(value: str) -> None:
    assert HungaryCountryPack().validate_postal_code(value)


@pytest.mark.parametrize("value", ["", "0110", "101", "10111", "H1011"])
def test_invalid_postal_codes(value: str) -> None:
    assert not HungaryCountryPack().validate_postal_code(value)


@pytest.mark.parametrize(
    "value", ["+36 1 234 5678", "+36 30 123 4567", "06 1 234 5678", "06-30-123-4567"]
)
def test_valid_phone_numbers(value: str) -> None:
    assert HungaryCountryPack().validate_phone(value)


@pytest.mark.parametrize("value", ["", "12345", "+49 30 1234567", "06 30 123"])
def test_invalid_phone_numbers(value: str) -> None:
    assert not HungaryCountryPack().validate_phone(value)


async def test_module_registers_the_pack_feature_and_service() -> None:
    result = await register_modules(
        {
            "tax_hu": ModuleEntry(
                manifest=ModuleManifest(
                    name="tax_hu",
                    version="0.1.0",
                    provides_features=("tax.provider.hu", "country.pack.hu"),
                ),
                module=tax_hu_module,
            )
        }
    )
    assert result.features.provider_of(country_pack_feature("HU")) is not None
    assert result.services.optional(country_pack_service_name("HU")) is not None
