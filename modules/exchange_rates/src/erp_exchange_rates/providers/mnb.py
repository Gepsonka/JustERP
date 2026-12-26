"""Hungarian National Bank (Magyar Nemzeti Bank): official forint rates.

The bank's SOAP service answers on plain HTTP only, where anybody on the way
could change a rate. The rate table on its website carries the same official
rates over HTTPS and takes a period, so this provider reads that table. It
is a web page, so the reader accepts exactly the layout it knows and refuses
anything else: a redesign shows up as "Unexpected answer" in the fetch log,
never as a wrong rate.

The rates are mid rates in forints for 1, 100 or 1000 units, published
around 11:00 on Hungarian working days.
"""

from __future__ import annotations

import re
from datetime import date, time
from html.parser import HTMLParser
from typing import Final
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from erp_exchange_rates.calendars import hungarian_holiday, is_weekend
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

__all__ = ["HungarianNationalBank"]

_TABLE_CLASS: Final = "pricetable"
#: Rows above the first day: currency codes, currency names, units.
_CODES, _NAMES, _UNITS = 0, 1, 2
_HEADER_ROWS: Final = 3
_NOT_QUOTED: Final = "-"

#: What the bank calls the currencies it quotes. A code over the wrong column
#: would pass every other check, so the two header rows must agree.
_CURRENCY_NAMES: Final = {
    "AUD": "ausztrál dollár",
    "BRL": "brazil reál",
    "CAD": "kanadai dollár",
    "CHF": "svájci frank",
    "CNY": "kínai jüan",
    "CZK": "cseh korona",
    "DKK": "dán korona",
    "EUR": "euro",
    "GBP": "angol font",
    "HKD": "hongkongi dollár",
    "IDR": "indonéz rúpia",
    "ILS": "izraeli sékel",
    "INR": "indiai rúpia",
    "ISK": "izlandi korona",
    "JPY": "japán jen",
    "KRW": "dél-koreai won",
    "MXN": "mexikói peso",
    "MYR": "maláj ringgit",
    "NOK": "norvég korona",
    "NZD": "új-zélandi dollár",
    "PHP": "fülöp-szigeteki peso",
    "PLN": "lengyel zloty",
    "RON": "román lej",
    "RSD": "szerb dinár",
    "RUB": "orosz rubel",
    "SEK": "svéd korona",
    "SGD": "szingapúri dollár",
    "THB": "thai bát",
    "TRY": "török líra",
    "UAH": "ukrán hrivnya",
    "USD": "USA dollár",
    "ZAR": "dél-afrikai rand",
}

_CODE: Final = re.compile(r"[A-Z]{3}", re.ASCII)
_UNIT: Final = re.compile(r"10{0,5}", re.ASCII)
#: "2026. december 23., szerda"
_DATE: Final = re.compile(r"(\d{4})\. (\w+) (\d{1,2})\., \w+")
_MONTHS: Final = (
    "január",
    "február",
    "március",
    "április",
    "május",
    "június",
    "július",
    "augusztus",
    "szeptember",
    "október",
    "november",
    "december",
)


class HungarianNationalBank:
    """The MNB's official rate table."""

    code: Final = "MNB"
    hosts: Final = frozenset({"www.mnb.hu"})
    rate_types: Final = frozenset({MID})
    timezone: Final = ZoneInfo("Europe/Budapest")
    #: The bank publishes around 11:00; the margin avoids asking too early.
    published_at: Final = time(11, 15)

    url: Final = "https://www.mnb.hu/arfolyam-tablazat"

    def publishes_on(self, day: date) -> bool:
        """Weekdays that are no Hungarian public holiday."""
        return not is_weekend(day) and not hungarian_holiday(day)

    def fetch(self, query: RateQuery, send: Send) -> list[DayRates]:
        """The table for the period of ``query``."""
        parameters = urlencode(
            {
                "deviza": "rbCurrencyActual",
                "devizaSelected": "EUR",
                "datefrom": query.first.isoformat(),
                "datetill": query.last.isoformat(),
                "order": "1",
            }
        )
        days = _read(send(Request(f"{self.url}?{parameters}")))
        outside = [day.day for day in days if not query.first <= day.day <= query.last]
        if outside:
            # The page ignored the period, so it may have ignored more.
            raise ProviderError(UNEXPECTED_ANSWER, f"rates for {outside[0]} were not asked for")
        return days


class _TableReader(HTMLParser):
    """The cell texts of the rate table, row by row."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._inside = False
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._inside = _TABLE_CLASS in (dict(attrs).get("class") or "").split()
        elif self._inside and tag == "tr":
            self.rows.append([])
        elif self._inside and tag in {"td", "th"} and self.rows:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            self._inside = False
        elif tag in {"td", "th"} and self._cell is not None:
            self.rows[-1].append(" ".join("".join(self._cell).split()))
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def _read(body: bytes) -> list[DayRates]:
    """The table as quotes; an empty period has the header rows only."""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProviderError(UNEXPECTED_ANSWER, "the page is not UTF-8") from exc
    reader = _TableReader()
    reader.feed(text)
    reader.close()
    rows = reader.rows
    if len(rows) < _HEADER_ROWS or any(len(row) != len(rows[_CODES]) for row in rows):
        raise ProviderError(UNEXPECTED_ANSWER, "the page has no rate table with equal rows")
    codes, units = rows[_CODES][1:], rows[_UNITS][1:]
    if not codes or not all(_CODE.fullmatch(code) for code in codes):
        raise ProviderError(UNEXPECTED_ANSWER, "the first table row does not list currencies")
    if len(set(codes)) != len(codes):
        raise ProviderError(UNEXPECTED_ANSWER, "a currency is listed twice")
    for code, name in zip(codes, rows[_NAMES][1:], strict=True):
        if name != _CURRENCY_NAMES.get(code, name):
            raise ProviderError(UNEXPECTED_ANSWER, f"{code} is called {name[:40]!r}")
    if not all(_UNIT.fullmatch(unit) for unit in units):
        raise ProviderError(UNEXPECTED_ANSWER, "the third table row does not list units")
    return [_day_rates(row, codes, units) for row in rows[_HEADER_ROWS:]]


def _day_rates(row: list[str], codes: list[str], units: list[str]) -> DayRates:
    day = _day(row[0])
    quotes = {
        code: Quote(
            code,
            int(unit),
            "HUF",
            positive_decimal(cell.replace(",", "."), where=f"rate of {code} on {day}"),
        )
        for code, unit, cell in zip(codes, units, row[1:], strict=True)
        if cell != _NOT_QUOTED and code != "HUF"
    }
    if not quotes:
        raise ProviderError(UNEXPECTED_ANSWER, f"no rates on {day}")
    return DayRates(day, "HUF", quotes)


def _day(text: str) -> date:
    match = _DATE.fullmatch(text)
    if match is not None and match[2].lower() in _MONTHS:
        try:
            return date(int(match[1]), _MONTHS.index(match[2].lower()) + 1, int(match[3]))
        except ValueError:
            pass
    raise ProviderError(UNEXPECTED_ANSWER, f"unexpected date {text[:40]!r}")
