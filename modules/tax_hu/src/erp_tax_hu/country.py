"""Hungarian country pack: regional defaults and tax-id validation (#64).

The pack owns the country rules; the kernel only sees the
:class:`erp_core.countries.CountryPack` contract. Validation is pure and
offline (no VIES/NAV lookup): a well-formed Hungarian adószám has a
checksum digit, an optional VAT code (1-5) and a two-digit county/group
code from the statutory table (02-20, 22-44 and 51). A ``HU`` prefix is
accepted for the EU VAT form.
"""

from __future__ import annotations

import re
from typing import Final

from erp_core.countries import CountryDefaults

__all__ = ["HU_DEFAULTS", "HungaryCountryPack", "is_hungarian_tax_id"]

#: Checksum weights for the first seven digits of a Hungarian tax number.
_WEIGHTS: Final = (9, 7, 3, 1, 9, 7, 3)
#: Statutory county/group codes attached to a full adószám.
_COUNTY_CODES: Final = r"0[2-9]|1\d|20|2[2-9]|3\d|4[0-4]|51"
_TAX_ID_BODY: Final = rf"[0-9]{{8}}(?:-[1-5](?:-(?:{_COUNTY_CODES}))?)?"
_HU_TAX_ID: Final = re.compile(rf"^(?:[Hh][Uu])?{_TAX_ID_BODY}$")

HU_DEFAULTS: Final = CountryDefaults(
    code="HU",
    name="Hungary",
    language="hu",
    locale="hu-HU",
    currency="HUF",
    tax_id_label="Adószám",
    tax_id_pattern=_HU_TAX_ID.pattern,
    tax_id_hint="10773381-2-44 / HU10773381",
    default_tax_provider="hu",
)


def _checksum_ok(digits: str) -> bool:
    """Hungarian check digit: ``(10 - sum(weights * first 7)) % 10``."""
    total = sum(int(digit) * weight for digit, weight in zip(digits[:7], _WEIGHTS, strict=True))
    expected = (10 - total % 10) % 10
    return expected == int(digits[7])


def is_hungarian_tax_id(value: str) -> bool:
    """Whether ``value`` is a well-formed Hungarian adószám / EU VAT number."""
    text = str(value or "").strip().upper().replace(" ", "")
    if not _HU_TAX_ID.fullmatch(text):
        return False
    digits = text.removeprefix("HU").replace("-", "")
    return _checksum_ok(digits)


class HungaryCountryPack:
    """The Hungarian regional defaults and offline validators."""

    code = "HU"

    def __init__(self) -> None:
        self.defaults = HU_DEFAULTS

    def validate_tax_id(self, value: str) -> bool:
        """Adószám: 8 digits + checksum, optional VAT code and county code."""
        return is_hungarian_tax_id(value)
