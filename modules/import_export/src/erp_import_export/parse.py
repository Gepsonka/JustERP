"""CSV/XLSX parsing and export sanitizing for transfers (issues #52, #223).

Security notes (each has a test):

* **Formula injection.** Exported cells that a spreadsheet app would run as
  a formula get a single quote in front (:func:`~erp_core.sdk.files.safe_cell`);
  negative numbers stay numbers. Uploaded values are data and are
  never evaluated — ``openpyxl`` loads with ``data_only=True`` (cached
  values only) and nothing here executes a formula.
* **Zip bombs / XML attacks in XLSX.** The archive is inspected with
  :mod:`zipfile` before ``openpyxl`` touches it: total uncompressed size
  and member count are capped. ``openpyxl`` never resolves external
  entities.
* **Content sniffing.** The extension picks the parser, but the content is
  verified too: CSV must decode as text, XLSX must start with the ZIP
  magic and open as a workbook. A renamed file fails with a 400, not a
  traceback.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal

from erp_core import errors
from erp_core.sdk.files import plain_cell, safe_cell
from erp_core.sdk.written import csv_delimiter

from erp_import_export import limits
from erp_import_export.cells import Cell, as_text, shows_percent, workbook_cell

TransferFormat = Literal["csv", "xlsx"]


@dataclass
class ParsedFile:
    """One uploaded file: its headings, and the cells below them."""

    format: TransferFormat
    columns: list[str]
    #: Row number as a spreadsheet shows it (the header is usually row 1), and its
    #: cells: at least one for each column, and more where the file has more.
    rows: list[tuple[int, list[Cell | None]]]
    #: What stands between the cells of a CSV.
    delimiter: str | None = None


def detect_format(file_name: str, data: bytes) -> TransferFormat:
    """Pick the parser from the extension, then verify the content magic."""
    lowered = (file_name or "").lower()
    if lowered.endswith(".csv"):
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise errors.ValidationError(
                f"Invalid {file_name!r}: CSV must be UTF-8 encoded",
                field_errors=[{"field": "file", "message": "CSV must be UTF-8 encoded"}],
            ) from exc
        return "csv"
    if lowered.endswith((".xlsx", ".xlsm")):
        if not data.startswith(b"PK\x03\x04"):
            raise errors.ValidationError(
                f"Invalid {file_name!r}: not an XLSX file (ZIP magic missing)",
                field_errors=[{"field": "file", "message": "not an XLSX file"}],
            )
        return "xlsx"
    raise errors.ValidationError(
        f"Invalid {file_name!r}: expected a .csv or .xlsx file",
        field_errors=[{"field": "file", "message": "expected a .csv or .xlsx file"}],
    )


def _check_dimensions(columns: list[str], row_count: int) -> None:
    if len(columns) > limits.MAX_IMPORT_COLUMNS:
        raise errors.ValidationError(
            f"Invalid file: {len(columns)} columns, at most {limits.MAX_IMPORT_COLUMNS}",
            field_errors=[
                {
                    "field": "file",
                    "message": f"at most {limits.MAX_IMPORT_COLUMNS} columns",
                }
            ],
        )
    if row_count > limits.MAX_IMPORT_ROWS:
        raise errors.ValidationError(
            f"Invalid file: {row_count} rows, at most {limits.MAX_IMPORT_ROWS}",
            field_errors=[{"field": "file", "message": f"at most {limits.MAX_IMPORT_ROWS} rows"}],
        )


def _can_be_stored(text: str) -> bool:
    """Postgres takes neither a NUL character nor half of a surrogate pair."""
    return re.search("[\x00\ud800-\udfff]", text) is None


def _check_headers(columns: list[str]) -> None:
    for position, name in enumerate(columns, start=1):
        if not _can_be_stored(name):
            readable = "".join(filter(_can_be_stored, name)).strip()
            raise errors.ValidationError(
                f"Invalid file: the header of column {position} ({readable!r}) has a character"
                " that cannot be stored",
                code="import_export.error.heading",
                params={"position": str(position), "column": readable},
                field_errors=[
                    {
                        "field": f"column_{position}",
                        "message": "column header has a character that cannot be stored",
                    }
                ],
            )
    blanks = [str(index + 1) for index, name in enumerate(columns) if not name.strip()]
    if blanks:
        raise errors.ValidationError(
            f"Invalid file: blank column header(s) at position(s) {', '.join(blanks)}",
            field_errors=[
                {"field": f"column_{position}", "message": "column header must not be blank"}
                for position in blanks
            ],
        )
    seen: dict[str, int] = {}
    for name in columns:
        seen[name] = seen.get(name, 0) + 1
    duplicates = sorted(name for name, count in seen.items() if count > 1)
    if duplicates:
        raise errors.ValidationError(
            f"Invalid file: duplicate column header(s): {', '.join(duplicates)}",
            field_errors=[
                {"field": name, "message": "duplicate column header"} for name in duplicates
            ],
        )


def parse_csv(data: bytes) -> ParsedFile:
    """Parse CSV (UTF-8 with or without BOM; delimiter ``,`` / ``;`` / tab)."""
    text = data.decode("utf-8-sig")
    delimiter = csv_delimiter(text)
    lines = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        grid = [(number, row) for number, row in enumerate(lines, start=1) if row]
    except csv.Error as exc:
        raise errors.ValidationError(
            f"Invalid file: {exc}", field_errors=[{"field": "file", "message": str(exc)}]
        ) from exc
    parsed = _table(
        "csv", [(number, [plain_cell(cell) or None for cell in row]) for number, row in grid]
    )
    parsed.delimiter = delimiter
    return parsed


def _table(kind: TransferFormat, grid: list[tuple[int, list[Cell | None]]]) -> ParsedFile:
    """The headings in the first row of ``grid`` and the rows below them."""
    if not grid:
        raise errors.ValidationError(
            "Invalid file: no header row found",
            field_errors=[{"field": "file", "message": "no header row found"}],
        )
    (_, header), *rows = grid
    columns = ["" if cell is None else as_text(cell).strip() for cell in header]
    _check_headers(columns)
    _check_dimensions(columns, len(rows))
    return ParsedFile(
        format=kind,
        columns=columns,
        rows=[(number, [*cells, *[None] * (len(columns) - len(cells))]) for number, cells in rows],
    )


def _guard_xlsx_archive(data: bytes) -> None:
    """Reject zip bombs before the workbook parser sees the file."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise errors.ValidationError(
            "Invalid file: not a readable XLSX archive",
            field_errors=[{"field": "file", "message": "not a readable XLSX archive"}],
        ) from exc
    with archive:
        members = archive.infolist()
        if len(members) > limits.MAX_XLSX_ARCHIVE_FILES:
            raise errors.ValidationError(
                f"Invalid file: {len(members)} archive members,"
                f" at most {limits.MAX_XLSX_ARCHIVE_FILES}",
                field_errors=[{"field": "file", "message": "archive has too many members"}],
            )
        uncompressed = sum(member.file_size for member in members)
        if uncompressed > limits.MAX_XLSX_UNCOMPRESSED_BYTES:
            raise errors.ValidationError(
                "Invalid file: XLSX uncompressed size exceeds"
                f" {limits.MAX_XLSX_UNCOMPRESSED_BYTES} bytes",
                field_errors=[{"field": "file", "message": "XLSX uncompressed size too large"}],
            )


def parse_xlsx(data: bytes) -> ParsedFile:
    """Parse the first worksheet (read-only, cached formula values only)."""
    _guard_xlsx_archive(data)
    try:
        from openpyxl import load_workbook  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover - dependency is installed
        raise errors.IntegrationError("XLSX support is not installed") from exc
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise errors.ValidationError(
            "Invalid file: not a readable XLSX workbook",
            field_errors=[{"field": "file", "message": "not a readable XLSX workbook"}],
        ) from exc
    try:
        sheet = workbook.active
        if sheet is None:
            raise errors.ValidationError(
                "Invalid file: workbook has no worksheets",
                field_errors=[{"field": "file", "message": "workbook has no worksheets"}],
            )
        grid: list[tuple[int, list[Cell | None]]] = []
        long_numbers = _long_numbers(data)
        for number, record in enumerate(sheet.iter_rows(), start=1):
            cells = [_xlsx_cell(cell, long_numbers) for cell in record]
            while cells and cells[-1] is None:
                cells.pop()
            if not cells:
                continue
            grid.append((number, cells))
            if len(grid) - 1 > limits.MAX_IMPORT_ROWS:
                raise errors.ValidationError(
                    f"Invalid file: more than {limits.MAX_IMPORT_ROWS} rows",
                    field_errors=[
                        {"field": "file", "message": f"at most {limits.MAX_IMPORT_ROWS} rows"}
                    ],
                )
    finally:
        workbook.close()
    return _table("xlsx", grid)


#: The number of a cell in the XML of a sheet, if it has decimals and could have more
#: than fifteen digits. A whole number comes from openpyxl with all of them.
_LONG_NUMBER: Final = re.compile(rb"v>\s*(-?[0-9]*\.[0-9]+(?:[eE][-+]?[0-9]+)?)\s*</")
_FLOAT_DIGITS: Final = 15


def _long_numbers(data: bytes) -> dict[float, str]:
    """Numbers with more digits than a float holds, by the float that openpyxl makes of them.

    openpyxl has no way to the text of a number, so this reads the sheets once more.
    """
    found: dict[float, str] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if not (name.startswith("xl/worksheets/") and name.endswith(".xml")):
                continue
            for number in _LONG_NUMBER.findall(archive.read(name)):
                text = number.decode()
                if len(Decimal(text).as_tuple().digits) > _FLOAT_DIGITS:
                    found.setdefault(float(text), text)
    return found


def _xlsx_cell(cell: Any, long_numbers: Mapping[float, str]) -> Cell | None:
    """What one workbook cell holds (formulas stay unevaluated data)."""
    value = cell.value
    if isinstance(value, str):
        value = plain_cell(value)
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    percent = is_number and shows_percent(cell.number_format)
    return workbook_cell(value, percent=percent, long_numbers=long_numbers)


def parse_file(file_name: str, data: bytes) -> ParsedFile:
    """Detect the format from the name (verifying content) and parse."""
    kind = detect_format(file_name, data)
    return parse_xlsx(data) if kind == "xlsx" else parse_csv(data)


def render_csv(header: list[str], rows: list[list[str]]) -> bytes:
    """Render an export/error CSV (UTF-8 BOM so Excel opens it correctly)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([safe_cell(cell) for cell in header])
    for row in rows:
        writer.writerow([safe_cell(cell) for cell in row])
    return "\ufeff".encode("utf-8") + buffer.getvalue().encode("utf-8")


def render_xlsx(header: list[str], rows: list[list[str]]) -> bytes:
    """Render an export XLSX (values only — no formulas are ever written)."""
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append([safe_cell(cell) for cell in header])
    for row in rows:
        sheet.append([safe_cell(cell) for cell in row])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
