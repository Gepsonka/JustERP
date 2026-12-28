"""What stands in the cells of an uploaded file, and in which way it is written (issue #546).

A CSV has texts only. A workbook has real numbers and dates too: those are taken
as they are, and only its texts depend on how the person writes numbers and dates
(:class:`Writing`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Final

from erp_core.sdk.written import (
    DATE_ORDERS,
    DECIMAL_SIGNS,
    DateOrder,
    DecimalSign,
    is_standard_date,
    orders_of,
    read_amount,
    read_date,
    read_datetime,
    read_number,
    read_percent,
    read_time,
    signs_of,
    usual_date_order,
    usual_decimal_sign,
    write_number,
)

DECIMAL_TYPES: Final = frozenset({"decimal", "currency", "percent", "quantity"})
NUMBER_TYPES: Final = DECIMAL_TYPES | {"int"}
DATE_TYPES: Final = frozenset({"date", "datetime"})

_MAX_WHOLE: Final = 2**63


@dataclass(frozen=True, slots=True)
class Percentage:
    """A workbook cell that shows a percent sign: ``value`` is 27 where it shows 27 %."""

    value: Decimal


@dataclass(frozen=True, slots=True)
class Doubtful:
    """A date of a workbook that programs disagree about."""

    text: str


type Cell = str | bool | Decimal | date | time | Percentage | Doubtful


@dataclass(frozen=True, slots=True)
class Writing:
    """How the numbers and dates of a file are written; ``None`` for nobody said it."""

    decimal_sign: DecimalSign | None = None
    date_order: DateOrder | None = None


def as_text(cell: Cell) -> str:
    """A cell in a text field."""
    match cell:
        case str(text) | Doubtful(text):
            pass
        case bool():
            text = "true" if cell else "false"
        case Decimal():
            text = _without_zeros(cell)
        case Percentage(value):
            text = f"{_without_zeros(value)}%"
        case datetime():
            text = cell.isoformat(" ") if cell.time() != time() else cell.date().isoformat()
        case _:
            text = cell.isoformat()
    return text


def _without_zeros(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def as_written(cell: Cell | None, writing: Writing) -> str:
    """A cell of the file in the error report, which people correct and import again."""
    match cell:
        case None:
            return ""
        case Decimal():
            return _number_as_written(cell, writing)
        case Percentage(value):
            return f"{_number_as_written(value, writing)}%"
        case _:
            return as_text(cell)


def _number_as_written(value: Decimal, writing: Writing) -> str:
    return write_number(Decimal(_without_zeros(value)), writing.decimal_sign or ".")


# ---------------------------------------------------------------------------
# Workbooks
# ---------------------------------------------------------------------------
#: Text in a number format, such as ``"%"`` or ``\%``, is no percent format.
_FORMAT_TEXT: Final = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.')
#: Excel counts a 29 February 1900 that never was, and other programs don't.
_FIRST_SURE_DAY: Final = date(1900, 3, 1)
#: With at most so many digits left of fifteen, the rest is a remainder of computing.
_SURELY_COMPUTED: Final = 12


def shows_percent(number_format: str) -> bool:
    """Whether a cell with this format shows its number times a hundred."""
    return "%" in _FORMAT_TEXT.sub("", number_format)


def workbook_cell(
    value: Any, *, percent: bool, long_numbers: Mapping[float, str] = MappingProxyType({})
) -> Cell | None:
    """A value of openpyxl. Empty texts are no value.

    ``long_numbers`` has the numbers that a float can't hold, as the file writes them.
    """
    cell: Cell | None
    match value:
        case bool() | time():
            cell = value
        case int() | float():
            cell = _workbook_number(value, long_numbers.get(value), percent=percent)
        case datetime() | date():
            day = value.date() if isinstance(value, datetime) else value
            cell = value if day >= _FIRST_SURE_DAY else Doubtful(str(value))
        case timedelta() if timedelta() <= value < timedelta(days=1):
            cell = (datetime.combine(_FIRST_SURE_DAY, time()) + value).time()
        case _:
            text = "" if value is None else str(value)
            cell = text if text.strip() else None
    return cell


def _workbook_number(value: float, written: str | None, *, percent: bool) -> Cell:
    """A workbook holds 0.1 + 0.2 as 0.30000000000000004 and shows fifteen digits.

    Such a remainder comes behind zeros or nines. Any other digit behind the
    fifteenth is a part of the number, and it stays. But Excel writes seventeen
    digits, and 53653292411.67 as 53653292411.669998: where the shorter number is
    the same float, it is the one that was meant.
    """
    number = Decimal(value if isinstance(value, int) else format(value, ".15g"))
    if not number.is_finite():
        return str(value)
    is_part = len(number.normalize().as_tuple().digits) > _SURELY_COMPUTED
    if written is not None and is_part and float(number) != value:
        number = Decimal(written)
    if not percent:
        return number
    # Not `number * 100`, which rounds to 28 digits.
    sign, digits, exponent = number.as_tuple()
    return Percentage(Decimal((sign, digits, int(exponent) + 2)))


# ---------------------------------------------------------------------------
# Reading a cell for a field
# ---------------------------------------------------------------------------
def _read_whole(text: str, sign: DecimalSign | None) -> int:
    """With a decimal point ``1.000`` is one, and with a comma it is a thousand."""
    number = read_number(text, sign)
    if number != int(number):
        raise ValueError("not a whole number")
    return int(number)


def _read_money(text: str, sign: DecimalSign | None) -> Decimal:
    return read_amount(text, sign)[0]


_NUMBER_TEXTS: Final[Mapping[str, Callable[[str, DecimalSign | None], Decimal | int]]] = {
    "int": _read_whole,
    "currency": _read_money,
    "percent": read_percent,
    "decimal": read_number,
    "quantity": read_number,
}


def read_as_number(kind: str, cell: Cell, sign: DecimalSign | None) -> Decimal | int:
    """The number in ``cell`` for a field of type ``kind``, or ``ValueError``."""
    if isinstance(cell, str):
        number = _NUMBER_TEXTS[kind](cell, sign)
    elif isinstance(cell, Percentage) and kind == "percent":
        number = cell.value
    elif isinstance(cell, Decimal):
        number = cell
    else:
        raise ValueError("not a number")
    if kind != "int":
        return number
    if number != int(number) or not -_MAX_WHOLE <= number < _MAX_WHOLE:
        raise ValueError("not a whole number that can be stored")
    return int(number)


def read_as_date(cell: Cell, order: DateOrder | None) -> date:
    """The day in ``cell``, or ``ValueError``."""
    if isinstance(cell, datetime):
        return cell.date()
    if isinstance(cell, date):
        return cell
    if isinstance(cell, str):
        return read_date(cell, order)
    raise ValueError("not a date")


def read_as_datetime(cell: Cell, order: DateOrder | None) -> datetime:
    """The point in time in ``cell``, or ``ValueError``."""
    if isinstance(cell, datetime):
        return cell
    if isinstance(cell, date):
        return datetime.combine(cell, time())
    if isinstance(cell, str):
        return read_datetime(cell, order)
    raise ValueError("not a date and time")


def read_as_time(cell: Cell) -> time:
    """The time of day in ``cell``, or ``ValueError``."""
    if isinstance(cell, time):
        return cell
    if isinstance(cell, str):
        return read_time(cell)
    raise ValueError("not a time")


# ---------------------------------------------------------------------------
# What a file shows about the way it is written
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Place:
    """A cell of the file."""

    row: int
    column: str
    text: str


@dataclass(frozen=True, slots=True)
class Evidence[Way]:
    """In which ways all values of a file can be read.

    ``texts`` says whether there was a text to read at all, and ``standard``
    whether there was an ISO date. ``clash`` are two values that no way fits both.
    """

    ways: frozenset[Way]
    texts: bool = False
    standard: bool = False
    clash: tuple[Place, Place] | None = None
    #: The first value of each set of ways that fits one.
    first: Mapping[frozenset[Way], Place] = field(default_factory=dict)

    def against(self, way: Way) -> Place | None:
        """A value that can be read, but not in this ``way``."""
        return next((place for fits, place in self.first.items() if way not in fits), None)


def _gather[Way](
    seen: Iterable[tuple[Place, frozenset[Way], bool]], every: tuple[Way, ...]
) -> Evidence[Way]:
    ways = frozenset(every)
    first: dict[frozenset[Way], Place] = {}
    texts = standard = False
    for place, fits, is_standard in seen:
        texts = True
        standard = standard or is_standard
        if not fits:
            continue  # No value in any way: a problem of its row.
        ways &= fits
        first.setdefault(fits, place)
    clash = next(
        ((a, b) for one, a in first.items() for two, b in first.items() if not one & two), None
    )
    return Evidence(ways, texts, standard, clash, first)


def numbers_seen(cells: Iterable[tuple[Place, str]]) -> Evidence[DecimalSign]:
    """Evidence of texts with the type of their field."""
    return _gather(
        ((place, signs_of(place.text, _NUMBER_TEXTS[kind]), False) for place, kind in cells),
        DECIMAL_SIGNS,
    )


def dates_seen(places: Iterable[Place]) -> Evidence[DateOrder]:
    """An ISO date fits every order, so it stands beside any other way."""
    return _gather(
        ((place, orders_of(place.text), is_standard_date(place.text)) for place in places),
        DATE_ORDERS,
    )


def suggest_sign(evidence: Evidence[DecimalSign], language: str) -> tuple[DecimalSign | None, str]:
    """``(way, where it is from)``: the file, else the person's language."""
    return _suggest(evidence, usual_decimal_sign(language))


def suggest_order(evidence: Evidence[DateOrder], language: str) -> tuple[DateOrder | None, str]:
    """Like :func:`suggest_sign`. Nothing but ISO dates means the year first."""
    if evidence.standard and len(evidence.ways) == len(DATE_ORDERS):
        return "ymd", "file"
    return _suggest(evidence, usual_date_order(language))


def _suggest[Way](evidence: Evidence[Way], usual: Way) -> tuple[Way | None, str]:
    if len(evidence.ways) == 1:
        return next(iter(evidence.ways)), "file"
    if usual in evidence.ways:
        return usual, "language"
    # The usual way fits nothing in this file, and more than one other does.
    return None, "undecided"


def two_currencies(places: Iterable[Place]) -> tuple[Place, Place] | None:
    """Two amounts of one column in different currencies, which would be added up as one."""
    first: dict[str, dict[str, Place]] = {}
    for place in places:
        for sign in signs_of(place.text, read_amount):
            currency = read_amount(place.text, sign)[1]
            if currency is not None:
                first.setdefault(place.column, {}).setdefault(currency, place)
    for found in first.values():
        if len(found) > 1:
            one, two, *_ = found.values()
            return one, two
    return None
