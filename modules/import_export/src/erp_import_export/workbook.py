"""The cells of a workbook, for no more work than its bytes ask for (issue #631).

A cell may stand in the last of a million rows, a format may be as long as the
file, and thousands of sheets may be the same one. ``load_workbook`` and
``iter_rows`` of openpyxl make up every cell in between and read every name,
style and sheet, so a file of two kilobytes kept a server busy for minutes. This
uses the parts of openpyxl that read what is in the file, and only what an
import needs: one sheet, its texts, and how its styles show a number.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Final

from erp_core import errors
from openpyxl.reader.excel import ExcelReader  # type: ignore[import-untyped]
from openpyxl.styles.numbers import (  # type: ignore[import-untyped]
    BUILTIN_FORMATS,
    is_date_format,
    is_timedelta_format,
)
from openpyxl.worksheet._reader import (  # type: ignore[import-untyped]
    DATA_TAG,
    ROW_TAG,
    VALUE_TAG,
    WorkSheetParser,
)
from openpyxl.xml.constants import ARC_STYLE, SHEET_MAIN_NS  # type: ignore[import-untyped]
from openpyxl.xml.functions import fromstring, iterparse  # type: ignore[import-untyped]

from erp_import_export import limits
from erp_import_export.cells import shows_percent

#: No spreadsheet has more rows, and none writes a longer format.
_LAST_ROW: Final = 1_048_576
_LONGEST_FORMAT: Final = 255


@dataclass(frozen=True, slots=True)
class SheetCell:
    """A cell that stands in the file."""

    column: int
    value: Any
    #: Whether it shows its number times a hundred.
    percent: bool
    #: What the file has for a number, with digits that a float would lose.
    written: str | None


def filled_rows(data: bytes) -> Iterator[tuple[int, list[SheetCell]]]:
    """The rows of the open worksheet that are in the file, each with its number."""
    reader = ExcelReader(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    with reader.archive as archive:
        reader.read_manifest()
        reader.read_strings()
        reader.read_workbook()
        formats = _formats(archive)
        percent = _styles(formats, shows_percent)
        with archive.open(_open_sheet(reader)) as source:
            parser = WorkSheetParser(
                source,
                reader.shared_strings,
                data_only=True,
                epoch=reader.wb.epoch,
                date_formats=_styles(formats, is_date_format),
                timedelta_formats=_styles(formats, is_timedelta_format),
            )
            last = characters = 0
            for row in _rows(source):
                number, cells = parser.parse_row(row)
                if not last < number <= _LAST_ROW:
                    raise ValueError(f"row {number} comes after row {last}")
                last = number
                characters += sum(len(c["value"]) for c in cells if isinstance(c["value"], str))
                _check_length(characters)
                yield (
                    number,
                    [
                        SheetCell(
                            cell["column"],
                            cell["value"],
                            percent=cell["style_id"] in percent,
                            written=element.findtext(VALUE_TAG),
                        )
                        for element, cell in zip(row, cells, strict=True)
                    ],
                )
                row.clear()


def _rows(source: Any) -> Iterator[Any]:
    """The rows in the XML of a sheet. What comes behind them is not read."""
    for _, element in iterparse(source):
        if element.tag == ROW_TAG:
            yield element
        elif element.tag == DATA_TAG:
            return


def _check_length(characters: int) -> None:
    """A text is in the file once, and any number of cells can show it."""
    if characters > limits.MAX_XLSX_UNCOMPRESSED_BYTES:
        raise errors.ValidationError(
            "Invalid file: the texts of all cells together exceed"
            f" {limits.MAX_XLSX_UNCOMPRESSED_BYTES} characters",
            field_errors=[{"field": "file", "message": "XLSX uncompressed size too large"}],
        )


def _open_sheet(reader: Any) -> str:
    """The path of the sheet that was open when the workbook was saved."""
    there = frozenset(reader.valid_files)
    sheets = [link for _, link in reader.parser.find_sheets() if link.target in there]
    index = reader.wb._active_sheet_index  # noqa: SLF001 `active` looks for loaded sheets
    if index >= len(sheets) or "chartsheet" in sheets[index].Type:
        raise errors.ValidationError(
            "Invalid file: workbook has no worksheets",
            field_errors=[{"field": "file", "message": "workbook has no worksheets"}],
        )
    return str(sheets[index].target)


def _formats(archive: Any) -> list[str]:
    """The number format of each style. One that is too long counts as none."""
    if ARC_STYLE not in archive.namelist():
        return []
    root = fromstring(archive.read(ARC_STYLE))
    main = f"{{{SHEET_MAIN_NS}}}"
    codes = dict(BUILTIN_FORMATS) | {
        int(entry.get("numFmtId")): entry.get("formatCode", "")
        for entry in root.iterfind(f"{main}numFmts/{main}numFmt")
    }
    ids = (int(style.get("numFmtId", 0)) for style in root.iterfind(f"{main}cellXfs/{main}xf"))
    found = (codes.get(number, "") for number in ids)
    return [code if len(code) <= _LONGEST_FORMAT else "" for code in found]


def _styles(formats: list[str], fits: Callable[[str], bool]) -> frozenset[int]:
    """The styles whose format fits. Each format is looked at once, not once per cell."""
    fitting = frozenset(filter(fits, frozenset(formats)))
    return frozenset(style for style, code in enumerate(formats) if code in fitting)
