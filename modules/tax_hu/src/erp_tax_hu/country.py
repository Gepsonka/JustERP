"""Hungarian country pack: regional defaults and tax-id validation (#64).

The pack owns the country rules; the kernel only sees the
:class:`erp_core.countries.CountryPack` contract. Validation is pure and
offline (no VIES/NAV lookup): a well-formed Hungarian adószám has a
checksum digit, an optional VAT code (1-5) and a two-digit county/group
code. A ``HU`` prefix is accepted for the EU VAT form.
"""

from __future__ import annotations

import re
from typing import Final

from erp_core.countries import CountryDefaults

__all__ = ["HU_DEFAULTS", "HungaryCountryPack", "is_hungarian_tax_id"]

#: Checksum weights for the first seven digits of a Hungarian tax number.
_WEIGHTS: Final = (9, 7, 3, 1, 9, 7, 3)

_HU_TAX_ID: Final = re.compile(r"^(?:\d{8}|\d{8}-\d|\d{8}-\d-\d{2})$")
_HU_POSTAL: Final = re.compile(r"^[1-9]\d{3}$")
_HU_PHONE: Final = re.compile(r"^(?:\+36|06)[ -]?(?:\d{1,2})[ -]?\d{3}[ -]?\d{3,4}$")

HU_DEFAULTS: Final = CountryDefaults(
    code="HU",
    name="Hungary",
    language="hu",
    locale="hu-HU",
    currency="HUF",
    # ISO 4217 keeps two minor units; CLDR displays HUF without fillér.
    currency_places=2,
    display_currency_places=0,
    date_format=None,
    number_format=None,
    first_weekday=0,
    address_format=("{postal_code} {city}", "{street} {house_number}"),
    postal_code_pattern=r"^[1-9]\d{3}$",
    phone_pattern=_HU_PHONE.pattern,
    tax_id_label="Adószám",
    tax_id_pattern=_HU_TAX_ID.pattern,
    tax_id_hint="12345674-1-42 or HU12345674",
    default_tax_provider="hu",
    fiscal_year_start=(1, 1),
)


def _checksum_ok(digits: str) -> bool:
    total = sum(int(digit) * weight for digit, weight in zip(digits[:7], _WEIGHTS, strict=True))
    return total % 10 == int(digits[7])


def is_hungarian_tax_id(value: str) -> bool:
    """Whether ``value`` is a well-formed Hungarian adószám / EU VAT number."""
    text = str(value or "").strip().upper().replace(" ", "")
    if text.startswith("HU"):
        text = text[2:]
    if not _HU_TAX_ID.fullmatch(text):
        return False
    digits = text.replace("-", "")
    if len(digits) == 11:
        vat_code = digits[8]
        county = digits[9:]
        if not vat_code.isdigit() or not 1 <= int(vat_code) <= 5:
            return False
        if not county.isdigit() or not 1 <= int(county) <= 99:
            return False
    return _checksum_ok(digits[:8])


class HungaryCountryPack:
    """The Hungarian regional defaults and offline validators."""

    code = "HU"

    def __init__(self) -> None:
        self.defaults = HU_DEFAULTS

    def validate_tax_id(self, value: str) -> bool:
        """Adószám: 8 digits + checksum, optional VAT code and county code."""
        return is_hungarian_tax_id(value)

    def validate_postal_code(self, value: str) -> bool:
        """Hungarian postal codes are four digits and never start with zero."""
        return bool(_HU_POSTAL.fullmatch(str(value or "").strip()))

    def validate_phone(self, value: str) -> bool:
        """Accept +36 / 06 forms with the usual 1-2 digit area code."""
        return bool(_HU_PHONE.fullmatch(str(value or "").strip()))
