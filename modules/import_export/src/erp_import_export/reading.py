"""How a file is read for a mapping: the suggested way, contradictions and samples (issue #546).

One way of writing counts for all numbers of an import and one for all dates.
The file itself suggests it, by the values that can be read in one way only; if it
has none, the person's language does. A file that shows two ways is not imported,
because half of its ambiguous values would be wrong without a word.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from itertools import islice, pairwise
from typing import Any, Final, Literal

from erp_core import errors
from erp_core.i18n.formats import decimal_places, format_date, format_datetime, format_number
from erp_core.time_zones import clock_change, current_zone

from erp_import_export import limits
from erp_import_export.cells import (
    DATE_TYPES,
    NUMBER_TYPES,
    Cell,
    Evidence,
    Place,
    Writing,
    as_text,
    dates_seen,
    numbers_seen,
    read_as_datetime,
    suggest_order,
    suggest_sign,
    two_currencies,
)
from erp_import_export.mapping import Reader, coerce_value
from erp_import_export.parse import ParsedFile

Clash = tuple[Literal["numbers", "dates", "currencies"], Place, Place]

_READ_AS_WRITTEN: Final = NUMBER_TYPES | DATE_TYPES
#: How an amount with two decimals looks when a comma cuts it.
_HALVES: Final = re.compile(r"-?[0-9]+,[0-9]{2}")


@dataclass(frozen=True, slots=True)
class MappedColumn:
    """A column that goes into a number or a date field."""

    name: str
    field: str
    type: str
    cells: tuple[tuple[int, Cell], ...]

    def texts(self) -> Iterator[Place]:
        """The cells whose meaning depends on how the person writes."""
        for row, cell in self.cells:
            if isinstance(cell, str):
                yield Place(row, self.name, cell)


@dataclass(frozen=True, slots=True)
class Setting:
    """A way of writing, and where it is from: chosen, file, language or undecided."""

    value: str | None
    source: str
    #: Whether anything in the file depends on it.
    matters: bool
    #: A value that shows that the file is not written in the chosen way.
    against: Place | None = None


@dataclass(frozen=True, slots=True)
class Reading:
    """How the number and date columns of a file are read, and what contradicts it."""

    writing: Writing
    decimal_sign: Setting
    date_order: Setting
    columns: tuple[MappedColumn, ...]
    clashes: tuple[Clash, ...]

    def disproved(self) -> Iterator[tuple[str, Place]]:
        """What the person chose although the file can only be read in another way."""
        for kind, setting in (("numbers", self.decimal_sign), ("dates", self.date_order)):
            if setting.against is not None:
                yield kind, setting.against


def mapped_columns(
    parsed: ParsedFile,
    mapping: Mapping[str, str | None],
    fields_by_name: Mapping[str, dict[str, Any]],
) -> tuple[MappedColumn, ...]:
    """The columns with numbers and dates. Rows that are not read at all are left out."""
    width = len(parsed.columns)
    found = []
    for index, name in enumerate(parsed.columns):
        field = fields_by_name.get(mapping.get(name) or "")
        if field is None or field["type"] not in _READ_AS_WRITTEN:
            continue
        cells = tuple(
            (row, cell)
            for row, cells in parsed.rows
            if len(cells) == width and (cell := cells[index]) is not None
        )
        found.append(MappedColumn(name, field["name"], field["type"], cells))
    return tuple(found)


def understand(columns: tuple[MappedColumn, ...], chosen: Writing, *, language: str) -> Reading:
    """The way ``chosen`` by the person, or else the suggested one, and what speaks against it."""
    numbers = [column for column in columns if column.type in NUMBER_TYPES]
    dates = [column for column in columns if column.type in DATE_TYPES]
    signs = numbers_seen((place, column.type) for column in numbers for place in column.texts())
    orders = dates_seen(place for column in dates for place in column.texts())
    currencies = two_currencies(
        place for column in numbers if column.type == "currency" for place in column.texts()
    )
    clashes: list[Clash] = []
    if signs.clash:
        clashes.append(("numbers", *signs.clash))
    if orders.clash:
        clashes.append(("dates", *orders.clash))
    if currencies:
        clashes.append(("currencies", *currencies))
    sign, sign_from = (
        (chosen.decimal_sign, "chosen") if chosen.decimal_sign else suggest_sign(signs, language)
    )
    order, order_from = (
        (chosen.date_order, "chosen") if chosen.date_order else suggest_order(orders, language)
    )
    return Reading(
        writing=Writing(sign, order),
        decimal_sign=Setting(sign, sign_from, signs.texts, _against(signs, chosen.decimal_sign)),
        date_order=Setting(order, order_from, orders.texts, _against(orders, chosen.date_order)),
        columns=columns,
        clashes=tuple(clashes),
    )


def _against[Way](evidence: Evidence[Way], chosen: Way | None) -> Place | None:
    """What speaks against the chosen way. With a contradiction, every way has something."""
    return None if chosen is None or evidence.clash else evidence.against(chosen)


def _disproof(kind: str, place: Place) -> tuple[str, dict[str, str]]:
    """The text key for a way that the file disproves, and what goes into it."""
    values = {"value": place.text.strip(), "row": str(place.row), "column": place.column}
    return f"import_export.error.disproved.{kind}", values


def _clash_values(clash: Clash) -> tuple[str, dict[str, str]]:
    """The text key of a contradiction and what goes into it."""
    kind, one, two = clash
    values = {"one": one.text.strip(), "two": two.text.strip()}
    values |= {"row_one": str(one.row), "row_two": str(two.row)}
    values |= {"column_one": one.column, "column_two": two.column}
    return f"import_export.error.two_ways.{kind}", values


def refuse_what_misleads(reading: Reading) -> None:
    """A 400 for a file that contradicts itself, or a way of writing that it disproves.

    Some of its values would be wrong then, and not only fail their row.
    """
    for clash in reading.clashes:
        key, values = _clash_values(clash)
        kind, one, two = clash
        raise errors.ValidationError(
            f"Invalid file: its {kind} are written in two ways, {one.text!r} in row {one.row}"
            f" and {two.text!r} in row {two.row}",
            code=key,
            params=values,
            field_errors=[
                {"field": f"row_{place.row}", "message": f"{place.column}: {place.text}"}
                for place in (one, two)
            ],
        )
    for way, place in reading.disproved():
        key, values = _disproof(way, place)
        raise errors.ValidationError(
            f"Invalid file: {place.text!r} in row {place.row} shows that its {way} are written"
            " in another way",
            code=key,
            params=values,
            field_errors=[
                {"field": f"row_{place.row}", "message": f"{place.column}: {place.text}"}
            ],
        )


def reading_view(reading: Reading, *, reader: Reader) -> dict[str, Any]:
    """The reading for the preview: samples as written and as read, in the person's format."""
    contradictions = []
    for clash in reading.clashes:
        key, values = _clash_values(clash)
        contradictions.append(reader.say(key, **values))
    problems = {}
    for kind, place in reading.disproved():
        key, values = _disproof(kind, place)
        problems[kind] = reader.say(key, **values)
    return {
        "decimal_sign": _setting_view(reading.decimal_sign, problems.get("numbers")),
        "date_order": _setting_view(reading.date_order, problems.get("dates")),
        "contradictions": contradictions,
        #: Whose clock the points in time are on, if the file has some.
        "time_zone": current_zone().key
        if any(column.type == "datetime" for column in reading.columns)
        else None,
        "columns": [
            {
                "column": column.name,
                "field": column.field,
                "values": [
                    _value_view(column, row, cell, reader) for row, cell in _telling(column, reader)
                ],
            }
            for column in reading.columns
        ],
    }


def _setting_view(setting: Setting, problem: str | None) -> dict[str, Any]:
    return {
        "value": setting.value,
        "source": setting.source,
        "matters": setting.matters,
        "problem": problem,
    }


def _value_view(column: MappedColumn, row: int, cell: Cell, reader: Reader) -> dict[str, Any]:
    """One value as written and as read. A ``note`` says that the clocks change then."""
    view: dict[str, Any] = {
        "row": row,
        "written": as_text(cell),
        "read": _sample(column, cell, reader),
    }
    if change := _clock_change(column, cell, reader):
        view["note"] = reader.say(f"import_export.reading.{change}")
    return view


def _clock_change(column: MappedColumn, cell: Cell, reader: Reader) -> str | None:
    """``skipped`` or ``repeated`` for a time that the clocks leave out or have twice."""
    if column.type != "datetime":
        return None
    try:
        return clock_change(read_as_datetime(cell, reader.writing.date_order))
    except ValueError:
        return None


def _telling(column: MappedColumn, reader: Reader) -> list[tuple[int, Cell]]:
    """A few different cells, in the order of the file.

    First some that can't be read, wherever they are, then a time that the clocks
    leave out and one that they have twice, and then the cells with more than
    digits, which show the way of reading.
    """
    row_of: dict[Cell, int] = {}
    for row, cell in column.cells:
        row_of.setdefault(cell, row)
    unreadable = list(
        islice(
            (cell for cell in row_of if not _is_read(column, cell, reader)),
            limits.UNREADABLE_SAMPLES,
        )
    )
    changes: dict[str, Cell] = {}
    for cell in row_of:
        if change := _clock_change(column, cell, reader):
            changes.setdefault(change, cell)
    first = [*unreadable, *changes.values()]
    rest = sorted(
        (cell for cell in row_of if cell not in first),
        key=lambda cell: as_text(cell).strip().isdigit(),
    )
    chosen = sorted([*first, *rest][: limits.SAMPLE_VALUES], key=row_of.__getitem__)
    return [(row_of[cell], cell) for cell in chosen]


def _is_read(column: MappedColumn, cell: Cell, reader: Reader) -> bool:
    try:
        coerce_value({"name": column.field, "type": column.type}, cell, reader)
    except ValueError:
        return False
    return True


def _sample(column: MappedColumn, cell: Cell, reader: Reader) -> str | None:
    try:
        value = coerce_value({"name": column.field, "type": column.type}, cell, reader)
    except ValueError:
        return None
    return _shown(value, column.type, reader.language)


def cut_number(
    parsed: ParsedFile, columns: tuple[MappedColumn, ...]
) -> tuple[int, str, str] | None:
    """A row with what may be the two halves of ``1234,56``: the comma split the cells.

    Nobody can know it, because 1234 and 56 can be two values. So this is a hint,
    and only where the second one goes into no number of its own.
    """
    if parsed.delimiter != ",":
        return None
    numbers = {column.name for column in columns if column.type in NUMBER_TYPES}
    for index, (name, after) in enumerate(pairwise(parsed.columns)):
        if name not in numbers or after in numbers:
            continue
        for row, cells in parsed.rows:
            one, two = cells[index], cells[index + 1]
            if isinstance(one, str) and isinstance(two, str) and _HALVES.fullmatch(f"{one},{two}"):
                return row, one, two
    return None


def _shown(value: Any, kind: str, language: str) -> str:
    """A value as the person reads it. The name of a month leaves no doubt about a date."""
    if isinstance(value, datetime):
        return format_datetime(value, locale=language, style="long")
    if isinstance(value, date):
        return format_date(value, locale=language, style="long")
    shown = format_number(value, locale=language, decimals=decimal_places(Decimal(value)))
    return f"{shown}%" if kind == "percent" else shown
