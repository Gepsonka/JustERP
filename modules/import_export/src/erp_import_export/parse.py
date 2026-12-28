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
from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING, Literal

from erp_core import errors
from erp_core.sdk.files import plain_cell, safe_cell
from erp_core.sdk.written import csv_delimiter

from erp_import_export import limits
from erp_import_export.cells import Cell, as_text, workbook_cell

if TYPE_CHECKING:
    from erp_import_export.workbook import SheetCell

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
            f"Invalid file: more than {limits.MAX_IMPORT_ROWS} rows",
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
        filled = ((number, row) for number, row in enumerate(lines, start=1) if row)
        # The heading, and one row more than an import takes: enough to refuse it.
        grid = list(islice(filled, limits.MAX_IMPORT_ROWS + 2))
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
    _check_dimensions(columns, len(rows))
    _check_headers(columns)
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
    """Parse the open worksheet (cached formula values only)."""
    _guard_xlsx_archive(data)
    try:
        grid = _xlsx_grid(data)
    except errors.ValidationError:
        raise
    except Exception as exc:
        raise errors.ValidationError(
            "Invalid file: not a readable XLSX workbook",
            field_errors=[{"field": "file", "message": "not a readable XLSX workbook"}],
        ) from exc
    return _table("xlsx", grid)


def _xlsx_grid(data: bytes) -> list[tuple[int, list[Cell | None]]]:
    # openpyxl takes long to load, and few processes read a workbook.
    from erp_import_export.workbook import filled_rows

    grid: list[tuple[int, list[Cell | None]]] = []
    for number, record in filled_rows(data):
        # A row that is wider than any import fails, and need not be wider still.
        cells = _xlsx_row(record, limits.MAX_IMPORT_COLUMNS + 1 if grid else None)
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
    return grid


def _xlsx_row(record: list[SheetCell], widest: int | None) -> list[Cell | None]:
    """The cells up to the last one that holds something."""
    cells: list[Cell | None] = []
    for cell in record:
        value = _xlsx_cell(cell)
        if value is None:
            continue
        width = min(cell.column, widest or cell.column)
        cells.extend([None] * (width - len(cells)))
        cells[width - 1] = value
    return cells


def _xlsx_cell(cell: SheetCell) -> Cell | None:
    """What one workbook cell holds (formulas stay unevaluated data)."""
    value = plain_cell(cell.value) if isinstance(cell.value, str) else cell.value
    return workbook_cell(value, percent=cell.percent, written=cell.written)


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
    from openpyxl import Workbook  # type: ignore[import-untyped]

    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append([safe_cell(cell) for cell in header])
    for row in rows:
        sheet.append([safe_cell(cell) for cell in row])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
