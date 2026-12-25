"""From published quotes to rates into one base currency, exactly.

A bank quotes against its own currency (the pivot). A rate into the base
currency is therefore published as is, turned around, or crossed through the
pivot. The calculation runs on fractions, so there is exactly one rounding,
at the end: half up to :data:`RATE_PLACES` decimals.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Final

from erp_exchange_rates.providers.base import DayRates, Quote

__all__ = [
    "CROSS",
    "INVERTED",
    "OWN_INVERTED",
    "PUBLISHED",
    "RATE_PLACES",
    "Conversion",
    "invert",
    "offers",
    "rates_into",
]

#: Decimals of a stored rate. Even one rupiah in euros keeps eight digits.
RATE_PLACES: Final = 12

#: ``method`` choices of ``FetchedRate``.
PUBLISHED: Final = "Published"
INVERTED: Final = "Inverted"
CROSS: Final = "Cross rate"
OWN_INVERTED: Final = "Own rate inverted"


@dataclass(frozen=True, slots=True)
class Conversion:
    """What one unit of a currency is worth in the base currency."""

    rate: Decimal
    method: str
    published: str


def _rounded(value: Fraction) -> Decimal:
    """``value`` (positive) with :data:`RATE_PLACES` decimals, half up."""
    scaled = value * 10**RATE_PLACES
    units = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    # Straight from the digits: decimal arithmetic would round to the context.
    whole, decimals = divmod(units, 10**RATE_PLACES)
    return Decimal(f"{whole}.{decimals:0{RATE_PLACES}d}".rstrip("0").rstrip("."))


def _in_pivot(quote: Quote, pivot: str) -> Fraction:
    """One unit of the quoted currency in the pivot currency."""
    if quote.counter == pivot:
        return Fraction(quote.value) / quote.units
    return quote.units / Fraction(quote.value)


def offers(day: DayRates, currency: str) -> bool:
    """Whether ``day`` can express a rate into ``currency``."""
    return currency == day.pivot or currency in day.quotes


def rates_into(
    base_currency: str, day: DayRates, currencies: Collection[str]
) -> dict[str, Conversion]:
    """Rates of ``currencies`` into ``base_currency``; unquoted ones are left out."""
    if not offers(day, base_currency):
        return {}
    base_quote = day.quotes.get(base_currency)
    base_value = Fraction(1) if base_quote is None else _in_pivot(base_quote, day.pivot)
    result: dict[str, Conversion] = {}
    for currency in sorted(set(currencies) - {base_currency}):
        quote = day.quotes.get(currency)
        if quote is None and currency != day.pivot:
            continue
        value = Fraction(1) if quote is None else _in_pivot(quote, day.pivot)
        rate = _rounded(value / base_value)
        if rate <= 0:
            continue  # worth less than the smallest storable rate
        used = [item for item in (quote, base_quote) if item is not None]
        if len(used) > 1:
            method = CROSS
        else:
            method = PUBLISHED if used[0].counter == base_currency else INVERTED
        result[currency] = Conversion(rate, method, "; ".join(str(item) for item in used))
    return result


def invert(rate: Decimal) -> Decimal:
    """The same rate seen from the other currency."""
    return _rounded(1 / Fraction(rate))
