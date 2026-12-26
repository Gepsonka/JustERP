"""Holding back rates that moved too far to be believed.

A bank's page can be wrong in ways no format check sees: a column shifted, a
decimal point lost. Such a rate would go straight into invoices, so one that
moved more than :data:`MAX_CHANGE` against the last accepted rate of its
currency is not stored until an administrator accepts it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Final
from uuid import UUID

from erp_exchange_rates.conversion import Conversion

__all__ = ["MAX_CHANGE", "HeldBack", "RateKey", "hold_back"]

#: A currency and a day; the other side is always the base currency.
type RateKey = tuple[UUID, date]

#: The largest believable change from one stored rate to the next. Ordinary
#: days stay far below it; a devaluation above it is worth a look by a person.
MAX_CHANGE: Final = Fraction(20, 100)


@dataclass(frozen=True, slots=True)
class HeldBack:
    """A published rate that was not stored, and the one it was compared with."""

    currency: UUID
    day: date
    rate: Decimal
    last: Decimal


def _moved_too_far(last: Decimal, rate: Decimal) -> bool:
    """Symmetric: a rate that halves and one that doubles are equally far."""
    low, high = sorted((Fraction(last), Fraction(rate)))
    return high > low * (1 + MAX_CHANGE)


def hold_back(
    wanted: Mapping[RateKey, Conversion],
    stored: Mapping[RateKey, Decimal],
    before: Mapping[UUID, Decimal],
) -> tuple[dict[RateKey, Conversion], list[HeldBack]]:
    """Split ``wanted`` into believable rates and the ones to hold back.

    ``stored`` are the automatic rates of the same period, ``before`` the last
    one of each currency before it. A rate that is stored already was accepted
    before. A currency without any earlier rate has nothing to compare with.
    """
    accepted: dict[RateKey, Conversion] = {}
    held: list[HeldBack] = []
    last = dict(before)
    for key in sorted({*wanted, *stored}, key=lambda item: (item[1], str(item[0]))):
        currency, day = key
        conversion = wanted.get(key)
        if conversion is None or conversion.rate == stored.get(key):
            last[currency] = stored[key]
            if conversion is not None:
                accepted[key] = conversion
            continue
        if currency in last and _moved_too_far(last[currency], conversion.rate):
            held.append(HeldBack(currency, day, conversion.rate, last[currency]))
            last[currency] = stored.get(key, last[currency])
            continue
        accepted[key] = conversion
        last[currency] = conversion.rate
    return accepted, held
