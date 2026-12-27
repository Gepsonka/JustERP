"""How a file is read for a mapping: the suggested way, contradictions and samples (issue #546).

One way of writing counts for all numbers of an import and one for all dates.
The file itself suggests it, by the values that can be read in one way only; if it
has none, the person's language does. A file that shows two ways is not imported,
because half of its ambiguous values would be wrong without a word.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final, Literal

from erp_core import errors
from erp_core.i18n.formats import decimal_places, format_date, format_datetime, format_number

from erp_import_export import limits
from erp_import_export.cells import (
    DATE_TYPES,
    NUMBER_TYPES,
    Cell,
    Place,
    Writing,
    as_text,
    dates_seen,
    numbers_seen,
    suggest_order,
    suggest_sign,
    two_currencies,
)
from erp_import_export.mapping import Reader, coerce_value
from erp_import_export.parse import ParsedFile

Clash = tuple[Literal["numbers", "dates", "currencies"], Place, Place]

_READ_AS_WRITTEN: Final = NUMBER_TYPES | DATE_TYPES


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

    def view(self) -> dict[str, Any]:
        """The setting in an API answer."""
        return {"value": self.value, "source": self.source, "matters": self.matters}


@dataclass(frozen=True, slots=True)
class Reading:
    """How the number and date columns of a file are read, and what contradicts it."""

    writing: Writing
    decimal_sign: Setting
    date_order: Setting
    columns: tuple[MappedColumn, ...]
    clashes: tuple[Clash, ...]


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
        decimal_sign=Setting(sign, sign_from, signs.texts),
        date_order=Setting(order, order_from, orders.texts),
        columns=columns,
        clashes=tuple(clashes),
    )


def _clash_values(clash: Clash) -> tuple[str, dict[str, str]]:
    """The text key of a contradiction and what goes into it."""
    kind, one, two = clash
    values = {"one": one.text.strip(), "two": two.text.strip()}
    values |= {"row_one": str(one.row), "row_two": str(two.row)}
    values |= {"column_one": one.column, "column_two": two.column}
    return f"import_export.error.two_ways.{kind}", values


def refuse_clashes(reading: Reading) -> None:
    """A 400 for a file that contradicts itself, with two of its values."""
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


def reading_view(reading: Reading, *, reader: Reader) -> dict[str, Any]:
    """The reading for the preview: samples as written and as read, in the person's format."""
    contradictions = []
    for clash in reading.clashes:
        key, values = _clash_values(clash)
        contradictions.append(reader.say(key, **values))
    return {
        "decimal_sign": reading.decimal_sign.view(),
        "date_order": reading.date_order.view(),
        "contradictions": contradictions,
        "columns": [
            {
                "column": column.name,
                "field": column.field,
                "values": [_sample(column, row, cell, reader) for row, cell in _telling(column)],
            }
            for column in reading.columns
        ],
    }


def _telling(column: MappedColumn) -> list[tuple[int, Cell]]:
    """A few different cells: first those with more than digits, which show how they are read."""
    row_of: dict[Cell, int] = {}
    for row, cell in column.cells:
        row_of.setdefault(cell, row)
    plain_last = sorted(row_of, key=lambda cell: as_text(cell).strip().isdigit())
    return sorted(
        ((row_of[cell], cell) for cell in plain_last[: limits.SAMPLE_VALUES]),
        key=lambda found: found[0],
    )


def _sample(column: MappedColumn, row: int, cell: Cell, reader: Reader) -> dict[str, Any]:
    try:
        value = coerce_value({"name": column.field, "type": column.type}, cell, reader)
    except ValueError:
        read = None
    else:
        read = _shown(value, column.type, reader.language)
    return {"row": row, "written": as_text(cell), "read": read}


def _shown(value: Any, kind: str, language: str) -> str:
    """A value as the person reads it. The name of a month leaves no doubt about a date."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return f"{format_datetime(moment, locale=language, style='long', time_zone='UTC')} UTC"
    if isinstance(value, date):
        return format_date(value, locale=language, style="long")
    shown = format_number(value, locale=language, decimals=decimal_places(Decimal(value)))
    return f"{shown}%" if kind == "percent" else shown
