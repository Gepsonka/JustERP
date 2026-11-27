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

    Only the fields consumed today are part of the contract: language,
    currency, the tax-id label/pattern/hint and the suggested default tax
    provider. Date/number formats come from CLDR; first weekday, address
    and fiscal-year rules stay module-local until a consumer exists.
    """

    code: str
    name: str
    language: str
    locale: str
    currency: str
    tax_id_label: str = "Tax ID"
    tax_id_pattern: str = ""
    tax_id_hint: str = ""
    default_tax_provider: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class CountryPack(Protocol):
    """The runtime-checkable contract every country pack implements."""

    code: str
    defaults: CountryDefaults

    def validate_tax_id(self, value: str) -> bool:
        """Whether a tax/VAT registration number is well formed for the country."""
        ...


def normalize_country_code(value: str | None) -> str:
    """ISO 3166-1 alpha-2 code, uppercase, or an empty string."""
    text = (value or "").strip().upper()
    return text if re.fullmatch(r"[A-Z]{2}", text) else ""
