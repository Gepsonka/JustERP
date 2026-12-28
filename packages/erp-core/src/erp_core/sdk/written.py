"""Numbers and dates as people write them, read without a guess (since SDK 1.24.0).

``1,234`` is a thousand or a bit more than one, and ``03.04.2026`` is in April or
in March. A module that reads a file or a free text gets the way it is written
from the person (:data:`DecimalSign`, :data:`DateOrder`) and passes it here. A
text that does not fit that way is a ``ValueError``, never another number.

Without a way (``None``) only a text that everybody reads alike counts: digits
with a decimal point (``1234.56``) and ISO dates (``2026-04-03``).

:func:`signs_of` and :func:`orders_of` tell in which ways a text can be read, to
suggest a way from what a file shows. :func:`usual_decimal_sign` and
:func:`usual_date_order` are what people of a language expect. Part of the module
SDK (:mod:`erp_core.sdk`).
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Iterable
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from itertools import islice
from typing import Final, Literal

from babel import Locale
from babel.numbers import list_currencies

from erp_core.i18n.formats import supported_locale

__all__ = [
    "DATE_ORDERS",
    "DECIMAL_SIGNS",
    "DateOrder",
    "DecimalSign",
    "csv_delimiter",
    "cut_decimals",
    "is_standard_date",
    "orders_of",
    "read_amount",
    "read_date",
    "read_datetime",
    "read_number",
    "read_percent",
    "read_time",
    "signs_of",
    "usual_date_order",
    "usual_decimal_sign",
    "write_number",
]

#: What stands before the decimals. The other of the two can only split thousands.
type DecimalSign = Literal[",", "."]
#: Which part of a date comes first, second and third.
type DateOrder = Literal["ymd", "dmy", "mdy"]

DECIMAL_SIGNS: Final[tuple[DecimalSign, ...]] = (",", ".")
DATE_ORDERS: Final[tuple[DateOrder, ...]] = ("ymd", "dmy", "mdy")

#: No-break, narrow no-break, thin and figure spaces are spaces, and the
#: typographic minus and apostrophe are the ones of the keyboard.
_SAME: Final = str.maketrans(
    {"\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u2007": " ", "\u2212": "-", "\u2019": "'"}
)

# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------
#: Either no separator, or one kind of it before each three digits.
_WHOLE: Final = r"[0-9]+|[1-9][0-9]{0,2}(?P<by>[ '%s])[0-9]{3}(?:(?P=by)[0-9]{3})*"
_BY_SIGN: Final[dict[DecimalSign, re.Pattern[str]]] = {
    ",": re.compile(rf"(?P<whole>{_WHOLE % '.'})?(?:,(?P<part>[0-9]+))?"),
    ".": re.compile(rf"(?P<whole>{_WHOLE % ','})?(?:\.(?P<part>[0-9]+))?"),
}
_PLAIN: Final = re.compile(r"-?[0-9]+(\.[0-9]+)?")

#: How a currency is written besides its ISO code. ``$`` and ``kr`` stay what
#: they are, because several countries have them.
_CURRENCY_WORDS: Final[dict[str, str]] = {
    "€": "EUR",
    "£": "GBP",
    "Ft": "HUF",
    "zł": "PLN",
    "Kč": "CZK",
    "R$": "BRL",
    "$": "$",
    "¥": "¥",
    "₹": "INR",
    "₺": "TRY",
    "₴": "UAH",
    "₽": "RUB",
    "₩": "KRW",
    "₪": "ILS",
    "kr.": "kr",
    "kr": "kr",
    "lei": "RON",
}
_WORDS: Final = "|".join(re.escape(word) for word in _CURRENCY_WORDS)
_CURRENCY_FIRST: Final = re.compile(rf"([A-Z]{{3}}|{_WORDS})(?![A-Za-z])")
_CURRENCY_LAST: Final = re.compile(rf"(?<![A-Za-z])([A-Z]{{3}}|{_WORDS})$")


@lru_cache(maxsize=1)
def _currency_codes() -> frozenset[str]:
    return frozenset(list_currencies())


def _currency(word: str) -> str | None:
    return _CURRENCY_WORDS.get(word) or (word if word in _currency_codes() else None)


def _without_currency(text: str) -> tuple[str, str | None]:
    """``text`` without the currency at its start or end, and which one it was."""
    first = _CURRENCY_FIRST.match(text)
    if first is not None and (currency := _currency(first[1])) is not None:
        return text[first.end() :], currency
    last = _CURRENCY_LAST.search(text)
    if last is not None and (currency := _currency(last[1])) is not None:
        return text[: last.start()], currency
    return text, None


def _without_sign(text: str) -> tuple[str, str | None]:
    """``text`` without its plus, minus or brackets, and ``+`` or ``-``."""
    if len(text) > 1:
        if text[0] == "(" and text[-1] == ")":
            return text[1:-1], "-"
        if text[0] in "+-":
            return text[1:], text[0]
        if text[-1] == "-":
            return text[:-1], "-"
    return text, None


def _unsigned(text: str, sign: DecimalSign) -> Decimal:
    found = _BY_SIGN[sign].fullmatch(text)
    if found is None or (found["whole"] is None and found["part"] is None):
        raise ValueError("not a number written this way")
    whole = "".join(filter(str.isdigit, found["whole"] or "0"))
    return Decimal(f"{whole}.{found['part']}" if found["part"] else whole)


def _plain_number(text: str) -> Decimal:
    """A number that nobody can read as another one."""
    if _PLAIN.fullmatch(text) is None:
        raise ValueError("not a plain number")
    value = Decimal(text) or Decimal(0)  # no minus zero
    try:
        other = _unsigned(text.removeprefix("-"), ",")
    except ValueError:
        return value
    if other != value.copy_abs():
        raise ValueError("can be read in two ways")
    return value


def read_amount(text: str, sign: DecimalSign | None) -> tuple[Decimal, str | None]:
    """A number that may name its currency: ``1 234,56 Ft``, ``-€5.00``, ``EUR 5``.

    The currency is its ISO code, or ``$``, ``¥`` or ``kr``, which several
    countries have. Negative is a minus in front or behind, or brackets.
    """
    rest = text.translate(_SAME).strip()
    if sign is None:
        return _plain_number(rest), None
    currency = minus = None
    while True:
        before = rest
        if currency is None:
            rest, currency = _without_currency(rest)
        if minus is None:
            rest, minus = _without_sign(rest.strip())
        rest = rest.strip()
        if rest == before:
            break
    value = _unsigned(rest, sign)
    # Not `-value`, which rounds to 28 digits.
    return (value.copy_negate() if minus == "-" and value else value), currency


def read_number(text: str, sign: DecimalSign | None) -> Decimal:
    """A bare number. A currency or a percent sign says that it is another thing."""
    value, currency = read_amount(text, sign)
    if currency is not None:
        raise ValueError("a currency is not a part of this number")
    return value


def read_percent(text: str, sign: DecimalSign | None) -> Decimal:
    """``27`` for ``27``, ``27%`` and ``27 %``: how percent fields hold it."""
    rest = text.strip()
    return read_number(rest.removesuffix("%") if sign is not None else rest, sign)


def signs_of(
    text: str, read: Callable[[str, DecimalSign], object] = read_number
) -> frozenset[DecimalSign]:
    """With which decimal signs ``read`` understands ``text``; none if it is no number."""
    return frozenset(sign for sign in DECIMAL_SIGNS if _reads(read, text, sign))


def write_number(value: Decimal, sign: DecimalSign = ".") -> str:
    """``value`` for a file, so that it can only be read as itself.

    ``1.234`` gets a fourth decimal: without it, the point could split thousands.
    """
    text = format(value, "f")
    if len(signs_of(text)) > 1 and "." in text:
        text += "0"
    return text.replace(".", sign)


def _reads[Way](read: Callable[[str, Way], object], text: str, way: Way) -> bool:
    try:
        read(text, way)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------------------
# Dates and times
# ---------------------------------------------------------------------------
_ISO_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: A year of two digits does not tell the century, so it makes no date.
_PARTS: Final = {"y": "(?P<y>[0-9]{4})", "m": "(?P<m>[0-9]{1,2})", "d": "(?P<d>[0-9]{1,2})"}


def _date_pattern(order: DateOrder) -> re.Pattern[str]:
    """Twice the same separator, and behind points possibly a last one (``2026. 04. 03.``)."""
    first, second, third = (_PARTS[part] for part in order)
    return re.compile(rf"{first}(?P<by>(?P<point>\.) ?|[-/]){second}(?P=by){third}(?(point)\.?)")


_DATE: Final[dict[DateOrder, re.Pattern[str]]] = {
    order: _date_pattern(order) for order in DATE_ORDERS
}
_TIME: Final = re.compile(
    r"(?P<hour>[0-9]{1,2}):(?P<minute>[0-9]{2})"
    r"(?::(?P<second>[0-9]{2})(?:[.,](?P<fraction>[0-9]{1,6})0*)?)?"
    r"(?: ?(?P<half>[AaPp])[Mm])?"
)
_HALF_DAY: Final = 12
_OFFSET: Final = re.compile(r"(?:Z|(?P<to>[+-])(?P<hours>[0-9]{2})(?::?(?P<minutes>[0-9]{2}))?)$")
#: A date, and behind a ``T`` or blanks a time of day.
_MOMENT: Final = re.compile(r"(?P<day>.*[0-9]\.?)(?:T| +)(?P<time>[0-9]{1,2}:.*)")


def is_standard_date(text: str) -> bool:
    """Whether the day of ``text`` is an ISO date, which has the same meaning everywhere."""
    return _ISO_DATE.fullmatch(_day_and_time(text)[0]) is not None


def _day_and_time(text: str) -> tuple[str, str | None]:
    plain = text.translate(_SAME).strip()
    moment = _MOMENT.fullmatch(plain)
    return (plain, None) if moment is None else (moment["day"], moment["time"])


def _read_day(text: str, order: DateOrder | None) -> date:
    if _ISO_DATE.fullmatch(text):
        return date.fromisoformat(text)
    found = None if order is None else _DATE[order].fullmatch(text)
    if found is None:
        raise ValueError("not a date written this way")
    return date(int(found["y"]), int(found["m"]), int(found["d"]))


def read_date(text: str, order: DateOrder | None) -> date:
    """A day, or the day of a point in time. An ISO date is read with every ``order``."""
    day, clock = _day_and_time(text)
    if clock is not None:
        _read_clock(clock)
    return _read_day(day, order)


def read_datetime(text: str, order: DateOrder | None) -> datetime:
    """A point in time, with an offset if the text has one; a day alone is its midnight."""
    day, clock = _day_and_time(text)
    return datetime.combine(_read_day(day, order), time() if clock is None else _read_clock(clock))


def read_time(text: str) -> time:
    """A time of day: ``9:05``, ``14:30:15``, ``2:30 PM``."""
    moment = _read_clock(text.translate(_SAME).strip())
    if moment.tzinfo is not None:
        raise ValueError("a time of day has no offset")
    return moment


def _read_clock(text: str) -> time:
    offset = _OFFSET.search(text)
    found = _TIME.fullmatch(text[: offset.start()].rstrip() if offset else text)
    if found is None:
        raise ValueError("not a time")
    hour = int(found["hour"])
    if found["half"]:
        if not 1 <= hour <= _HALF_DAY:
            raise ValueError("not a time of a twelve-hour clock")
        hour = hour % _HALF_DAY + (_HALF_DAY if found["half"] in "Pp" else 0)
    zone = None
    if offset is not None:
        away = timedelta(hours=int(offset["hours"] or 0), minutes=int(offset["minutes"] or 0))
        zone = timezone(-away if offset["to"] == "-" else away)
    return time(
        hour,
        int(found["minute"]),
        int(found["second"] or 0),
        int((found["fraction"] or "").ljust(6, "0")),
        tzinfo=zone,
    )


def orders_of(text: str) -> frozenset[DateOrder]:
    """With which orders ``text`` is a date or a point in time; none if it is neither."""
    return frozenset(order for order in DATE_ORDERS if _reads(read_date, text, order))


# ---------------------------------------------------------------------------
# What to expect
# ---------------------------------------------------------------------------
def usual_decimal_sign(language: str) -> DecimalSign:
    """The decimal sign that readers of ``language`` use."""
    symbols = Locale.parse(supported_locale(language)).number_symbols
    return "," if symbols.get("latn", {}).get("decimal") == "," else "."


def usual_date_order(language: str) -> DateOrder:
    """The order of a short date in ``language``."""
    pattern = str(Locale.parse(supported_locale(language)).date_formats["short"].pattern)
    order = "".join(sorted("ymd", key=pattern.lower().find))
    return next((known for known in DATE_ORDERS if known == order), "ymd")


def csv_delimiter(text: str) -> str:
    """What stands between the cells of a CSV file: a comma, a semicolon or a tab.

    The one that gives the first rows as many cells as the heading has. Decimal
    commas in a file with semicolons don't mislead it, which they do with
    :class:`csv.Sniffer`.
    """

    def fit(delimiter: str) -> tuple[bool, float, int]:
        lines = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        try:
            widths = [len(row) for row in islice(filter(None, lines), 50)]
        except csv.Error:
            widths = []
        if not widths:
            return False, 0.0, 0
        alike = sum(width == widths[0] for width in widths) / len(widths)
        return widths[0] > 1, alike, widths[0]

    # A comma also stands in numbers and sentences, so it is the last one asked.
    return max(("\t", ";", ","), key=fit)


#: The two halves of an amount that a comma cut, with two decimals or one.
_HALVES: Final = re.compile(r"-?[0-9]+,[0-9]{1,2}")
_USUAL_DECIMALS: Final = 2


def cut_decimals(pairs: Iterable[tuple[str, str]]) -> int | None:
    """The place of a pair that may be the two halves of ``1234,56``, if there is one.

    ``pairs`` are the cells of a number's column and the ones behind them, in a
    CSV file with commas between the cells (since SDK 1.31.0). Nobody can know
    it, because 1234 and 56 can be two values: ask the person. It is asked only
    if every pair with a second cell looks like that.
    """
    found = None
    for place, (one, two) in enumerate(pairs):
        decimals = two.strip()
        if not decimals:
            continue
        if not _HALVES.fullmatch(f"{one.strip()},{decimals}"):
            return None
        if found is None and len(decimals) == _USUAL_DECIMALS:
            found = place
    return found
