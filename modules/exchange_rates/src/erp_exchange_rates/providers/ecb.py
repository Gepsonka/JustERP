"""European Central Bank: euro foreign exchange reference rates.

One XML file holds the last 90 days, so a single request brings the newest
rates and any correction of earlier ones. The rates are mid rates for
information, published around 16:00 Central European Time on TARGET days.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, time
from typing import Final
from zoneinfo import ZoneInfo

from erp_exchange_rates.calendars import is_weekend, target_holiday
from erp_exchange_rates.providers.base import (
    MID,
    UNEXPECTED_ANSWER,
    DayRates,
    ProviderError,
    Quote,
    RateQuery,
    Request,
    Send,
)
from erp_exchange_rates.providers.numbers import positive_decimal
from erp_exchange_rates.safe_xml import UnsafeXmlError, parse_xml

__all__ = ["EuropeanCentralBank"]

_CODE: Final = re.compile(r"[A-Z]{3}", re.ASCII)


class EuropeanCentralBank:
    """The ECB's 90-day reference rate file."""

    code: Final = "ECB"
    hosts: Final = frozenset({"www.ecb.europa.eu"})
    rate_types: Final = frozenset({MID})
    timezone: Final = ZoneInfo("Europe/Berlin")
    #: The bank says "around 16:00"; the margin avoids asking too early.
    published_at: Final = time(16, 15)

    url: Final = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"

    def publishes_on(self, day: date) -> bool:
        """TARGET business days."""
        return not is_weekend(day) and not target_holiday(day)

    def fetch(self, query: RateQuery, send: Send) -> list[DayRates]:
        """The days of ``query`` found in the 90-day file."""
        return _read(send(Request(self.url)), query)


def _read(body: bytes, query: RateQuery) -> list[DayRates]:
    """``<Cube time="..."><Cube currency="USD" rate="1.0695"/>...`` as quotes.

    Only the days asked for are judged: a flaw in an old one must not stop
    today's rates.
    """
    try:
        elements = parse_xml(body)
    except UnsafeXmlError as exc:
        raise ProviderError(UNEXPECTED_ANSWER, str(exc)) from exc
    cubes = [attributes for name, attributes in elements if name == "Cube"]
    result: list[DayRates] = []
    for day, rates in _by_day(cubes):
        if query.first <= day <= query.last:
            if not rates:
                raise ProviderError(UNEXPECTED_ANSWER, f"no rates on {day}")
            quotes = [_quote(rate) for rate in rates]
            result.append(DayRates(day, "EUR", {quote.counter: quote for quote in quotes}))
    return sorted(result, key=lambda item: item.day)


def _by_day(cubes: list[Mapping[str, str]]) -> list[tuple[date, list[Mapping[str, str]]]]:
    """The rate elements below each day; a day comes before its rates."""
    days: list[tuple[date, list[Mapping[str, str]]]] = []
    for cube in cubes:
        if "time" in cube:
            days.append((_day(cube["time"]), []))
        elif "currency" in cube:
            if not days:
                raise ProviderError(UNEXPECTED_ANSWER, "a rate stands before the first day")
            days[-1][1].append(cube)
    if not days:
        raise ProviderError(UNEXPECTED_ANSWER, "the file contains no rates")
    return days


def _quote(attributes: Mapping[str, str]) -> Quote:
    currency = attributes["currency"]
    if not _CODE.fullmatch(currency):
        raise ProviderError(UNEXPECTED_ANSWER, f"unexpected currency {currency[:40]!r}")
    value = positive_decimal(attributes.get("rate", ""), where=f"rate of {currency}")
    return Quote("EUR", 1, currency, value)


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ProviderError(UNEXPECTED_ANSWER, f"unexpected date {text[:40]!r}") from exc
