"""European Central Bank: euro foreign exchange reference rates.

One XML file holds the last 90 days, so a single request brings the newest
rates and any correction of earlier ones. The rates are mid rates for
information, published around 16:00 Central European Time on TARGET days.
"""

from __future__ import annotations

import re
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
        days = _read(send(Request(self.url)))
        return [day for day in days if query.first <= day.day <= query.last]


def _read(body: bytes) -> list[DayRates]:
    """``<Cube time="..."><Cube currency="USD" rate="1.0695"/>...`` as quotes."""
    try:
        elements = parse_xml(body)
    except UnsafeXmlError as exc:
        raise ProviderError(UNEXPECTED_ANSWER, str(exc)) from exc
    quotes_by_day: dict[date, dict[str, Quote]] = {}
    quotes: dict[str, Quote] | None = None
    for name, attributes in elements:
        if name != "Cube":
            continue
        if "time" in attributes:
            quotes = quotes_by_day.setdefault(_day(attributes["time"]), {})
        elif "currency" in attributes:
            currency = attributes["currency"]
            if quotes is None or not _CODE.fullmatch(currency):
                raise ProviderError(UNEXPECTED_ANSWER, f"unexpected currency {currency[:40]!r}")
            value = positive_decimal(attributes.get("rate", ""), where=f"rate of {currency}")
            quotes[currency] = Quote("EUR", 1, currency, value)
    if not quotes_by_day:
        raise ProviderError(UNEXPECTED_ANSWER, "the file contains no rates")
    for day, published in quotes_by_day.items():
        if not published:
            raise ProviderError(UNEXPECTED_ANSWER, f"no rates on {day}")
    return [DayRates(day, "EUR", quotes) for day, quotes in sorted(quotes_by_day.items())]


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ProviderError(UNEXPECTED_ANSWER, f"unexpected date {text[:40]!r}") from exc
