"""Country pack data types and the kernel contract (issue #64).

A country pack is an optional module that declares the regional defaults
the platform can use without naming that module: language and locale,
display currency and its places, date/number overrides, first weekday,
address and phone shapes, the tax-id label and validation, the default
tax provider code and the fiscal-year start. The kernel only knows this
protocol; an optional country module (for example the Hungary pack) registers through the
service registry under ``country.pack.<code>``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

__all__ = ["CountryDefaults", "CountryPack"]


@dataclass(frozen=True, slots=True)
class CountryDefaults:
    """Regional defaults one country pack declares.

    ``currency_places`` is the storage scale ISO 4217 assigns the currency
    (HUF keeps two minor units when stored), while
    ``display_currency_places`` is what CLDR shows for money (HUF shows
    none). ``None`` means "use CLDR's own default". Date and number format
    overrides are only needed where CLDR's choice is wrong for the country;
    empty means CLDR.
    """

    code: str
    name: str
    language: str
    locale: str
    currency: str
    currency_places: int = 2
    display_currency_places: int | None = None
    date_format: str | None = None
    number_format: str | None = None
    first_weekday: int = 0
    address_format: tuple[str, ...] = ()
    postal_code_pattern: str = ""
    phone_pattern: str = ""
    tax_id_label: str = "Tax ID"
    tax_id_pattern: str = ""
    tax_id_hint: str = ""
    default_tax_provider: str | None = None
    fiscal_year_start: tuple[int, int] = (1, 1)
    metadata: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class CountryPack(Protocol):
    """The runtime-checkable contract every country pack implements."""

    code: str
    defaults: CountryDefaults

    def validate_tax_id(self, value: str) -> bool:
        """Whether a tax/VAT registration number is well formed for the country."""
        ...

    def validate_postal_code(self, value: str) -> bool:
        """Whether a postal code is well formed for the country."""
        ...

    def validate_phone(self, value: str) -> bool:
        """Whether a phone number is well formed for the country."""
        ...


def normalize_country_code(value: str | None) -> str:
    """ISO 3166-1 alpha-2 code, uppercase, or an empty string."""
    text = (value or "").strip().upper()
    return text if re.fullmatch(r"[A-Z]{2}", text) else ""
