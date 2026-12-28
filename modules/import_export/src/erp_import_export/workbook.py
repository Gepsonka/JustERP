"""The cells of a workbook, for no more work than its bytes ask for (issue #631).

A cell may stand in the last of a million rows, a format may be as long as the
file, and thousands of sheets may be the same one. ``load_workbook`` and
``iter_rows`` of openpyxl make up every cell in between and read every name,
style and sheet, so a file of two kilobytes kept a server busy for minutes. This
uses the parts of openpyxl that read what is in the file, and only what an
import needs: one sheet, its texts, and how its styles show a number. The sheet and
the texts are read element by element, and both have a limit.
"""

from __future__ import annotations

import io
import itertools
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Final

from openpyxl import DEFUSEDXML  # type: ignore[import-untyped]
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
from openpyxl.xml.constants import (  # type: ignore[import-untyped]
    ARC_STYLE,
    SHARED_STRINGS,
    SHEET_MAIN_NS,
)
from openpyxl.xml.functions import fromstring, iterparse  # type: ignore[import-untyped]

from erp_import_export import limits
from erp_import_export.cells import shows_percent
from erp_import_export.parse import refused

if not DEFUSEDXML:
    # openpyxl reads without it as well, and a file of 2 kB can then fill the memory.
    raise ImportError("reading workbooks needs defusedxml")

#: No spreadsheet has more rows, and none writes a longer format.
_LAST_ROW: Final = 1_048_576
_LONGEST_FORMAT: Final = 255
#: Elements of the XML until a row or a text ends. A full row has 16,384 cells.
_ELEMENTS_AT_ONCE: Final = 200_000
#: Elements of the texts and the sheet together. The largest import, 10,000 rows of 100
#: cells with a text of its own in each, has 4,010,000.
_ELEMENTS: Final = 4_200_000
#: Bytes of any other part, which is read as a whole. The styles of a workbook with all of
#: the 65,000 formats that Excel allows have about 14 MiB.
_WHOLE_PART: Final = 16 * 1024 * 1024
_MAIN: Final = f"{{{SHEET_MAIN_NS}}}"


@dataclass(frozen=True, slots=True)
class SheetCell:
    """A cell that stands in the file."""

    column: int
    value: Any
    #: Whether it shows its number times a hundred.
    percent: bool
    #: What the file has for a number, with digits that a float would lose.
    written: str | None


class _Archive(zipfile.ZipFile):
    """What openpyxl reads at once is small. The sheet and the texts are opened instead."""

    def read(self, name: Any, pwd: bytes | None = None) -> bytes:
        if self.getinfo(name).file_size > _WHOLE_PART:
            raise _too_large(f"{name} has over {_WHOLE_PART} bytes")
        return super().read(name, pwd)


def filled_rows(data: bytes) -> Iterator[tuple[int, list[SheetCell]]]:
    """The rows of the open worksheet that are in the file, each with its number."""
    reader = ExcelReader(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    reader.archive.close()
    counter = itertools.count()
    with _Archive(io.BytesIO(data)) as archive:
        reader.archive = archive
        reader.read_manifest()
        reader.shared_strings = _texts(reader, counter)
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
            for row in _each(source, ROW_TAG, counter, until=DATA_TAG):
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


def _each(
    source: Any, tag: str, counter: Iterator[int], *, until: str | None = None
) -> Iterator[Any]:
    """The elements ``tag``, one at a time. What comes behind ``until`` is not read."""
    ended = next(counter)
    for count, (_, element) in zip(counter, iterparse(source), strict=False):
        if count - ended > _ELEMENTS_AT_ONCE or count > _ELEMENTS:
            raise _too_large("the workbook has too many elements")
        if element.tag == tag:
            ended = count
            yield element
            element.clear()
        elif element.tag == until:
            return


def _texts(reader: Any, counter: Iterator[int]) -> list[str]:
    """The texts that cells refer to by number, without their formatting."""
    part = reader.package.find(SHARED_STRINGS)
    if part is None:
        return []
    with reader.archive.open(part.PartName[1:]) as source:
        return [
            "".join(
                piece.text or ""
                for path in (f"{_MAIN}t", f"{_MAIN}r/{_MAIN}t")
                for piece in text.iterfind(path)
            ).replace("x005F_", "")
            for text in _each(source, f"{_MAIN}si", counter)
        ]


def _too_large(problem: str) -> Exception:
    return refused(problem, "unpacked_too_large", "XLSX uncompressed size too large")


def _check_length(characters: int) -> None:
    """A text is in the file once, and any number of cells can show it."""
    if characters > limits.MAX_XLSX_UNCOMPRESSED_BYTES:
        raise _too_large("the texts of all cells together exceed the limit")


def _open_sheet(reader: Any) -> str:
    """The path of the sheet that was open when the workbook was saved."""
    there = frozenset(reader.valid_files)
    sheets = [link for _, link in reader.parser.find_sheets() if link.target in there]
    index = reader.wb._active_sheet_index  # noqa: SLF001 `active` looks for loaded sheets
    if index >= len(sheets):
        said = "workbook has no worksheets"
        raise refused(said, "no_workbook", said)
    if "chartsheet" in sheets[index].Type:
        said = "the open sheet of the workbook is a chart"
        raise refused(said, "chart_sheet", said)
    return str(sheets[index].target)


def _formats(archive: Any) -> list[str]:
    """The number format of each style. One that is too long counts as none."""
    if ARC_STYLE not in archive.namelist():
        return []
    root = fromstring(archive.read(ARC_STYLE))
    codes = dict(BUILTIN_FORMATS) | {
        int(entry.get("numFmtId")): entry.get("formatCode", "")
        for entry in root.iterfind(f"{_MAIN}numFmts/{_MAIN}numFmt")
    }
    ids = (int(style.get("numFmtId", 0)) for style in root.iterfind(f"{_MAIN}cellXfs/{_MAIN}xf"))
    found = (codes.get(number, "") for number in ids)
    return [code if len(code) <= _LONGEST_FORMAT else "" for code in found]


def _styles(formats: list[str], fits: Callable[[str], bool]) -> frozenset[int]:
    """The styles whose format fits. Each format is looked at once, not once per cell."""
    fitting = frozenset(filter(fits, frozenset(formats)))
    return frozenset(style for style, code in enumerate(formats) if code in fitting)
