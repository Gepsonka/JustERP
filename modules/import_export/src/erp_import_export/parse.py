"""CSV/XLSX parsing and export sanitizing for transfers (issues #52, #223).

Security notes (each has a test):

* **Formula injection.** Exported cells starting with ``=``, ``+``, ``-``,
  ``@``, tab or carriage return are prefixed with a single quote so
  spreadsheet apps treat them as text. Uploaded values are data and are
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
import zipfile
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from erp_core import errors

from erp_import_export import limits

TransferFormat = Literal["csv", "xlsx"]

_CSV_DELIMITERS: Final[tuple[str, ...]] = (",", ";", "\t")

#: Cell prefixes that make spreadsheet apps execute the cell. Exported
#: values starting with one are single-quote prefixed (§23).
_FORMULA_PREFIXES: Final[tuple[str, ...]] = ("=", "+", "-", "@", "\t", "\r")


@dataclass
class ParsedFile:
    """One uploaded file, parsed to text keyed by header."""

    format: TransferFormat
    columns: list[str]
    #: Row number (1-based, header is row 1) to raw cell list, in order.
    rows: list[tuple[int, list[str | None]]]
    #: Original string values per row, for the error report.
    raw_by_row: dict[int, dict[str, str]] = field(default_factory=dict)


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


def _check_headers(columns: list[str]) -> None:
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
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(_CSV_DELIMITERS))
    except csv.Error:
        dialect = csv.excel
    if dialect.delimiter not in _CSV_DELIMITERS:
        dialect.delimiter = ","
    reader = csv.reader(io.StringIO(text), dialect)
    grid = [row for row in reader if row]
    if not grid:
        raise errors.ValidationError(
            "Invalid file: no header row found",
            field_errors=[{"field": "file", "message": "no header row found"}],
        )
    columns = [cell.strip() for cell in grid[0]]
    _check_headers(columns)
    _check_dimensions(columns, len(grid) - 1)
    rows: list[tuple[int, list[str | None]]] = []
    raw_by_row: dict[int, dict[str, str]] = {}
    for lineno, cells in enumerate(grid[1:], start=2):
        padded = [*cells, *[None] * (len(columns) - len(cells))][: len(columns)]
        values = [cell if cell != "" else None for cell in padded]
        raw_by_row[lineno] = {
            columns[index]: cells[index] if index < len(cells) else ""
            for index in range(len(columns))
        }
        rows.append((lineno, values))
    return ParsedFile(format="csv", columns=columns, rows=rows, raw_by_row=raw_by_row)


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
        grid: list[list[str | None]] = []
        for record in sheet.iter_rows(values_only=True):
            cells = [_xlsx_cell(cell) for cell in record]
            if all(cell is None for cell in cells):
                continue
            grid.append(cells)
            if len(grid) - 1 > limits.MAX_IMPORT_ROWS:
                raise errors.ValidationError(
                    f"Invalid file: more than {limits.MAX_IMPORT_ROWS} rows",
                    field_errors=[
                        {"field": "file", "message": f"at most {limits.MAX_IMPORT_ROWS} rows"}
                    ],
                )
    finally:
        workbook.close()
    if not grid:
        raise errors.ValidationError(
            "Invalid file: no header row found",
            field_errors=[{"field": "file", "message": "no header row found"}],
        )
    width = max(len(row) for row in grid)
    header_row = grid[0]
    columns = [(cell.strip() if cell is not None else "") for cell in header_row]
    _check_headers(columns)
    _check_dimensions(columns, len(grid) - 1)
    rows: list[tuple[int, list[str | None]]] = []
    raw_by_row: dict[int, dict[str, str]] = {}
    for lineno, cells in enumerate(grid[1:], start=2):
        padded = [*cells, *[None] * (width - len(cells))][:width]
        raw_by_row[lineno] = {
            columns[index]: ("" if padded[index] is None else str(padded[index]))
            for index in range(width)
        }
        rows.append((lineno, padded))
    return ParsedFile(format="xlsx", columns=columns, rows=rows, raw_by_row=raw_by_row)


def _xlsx_cell(cell: Any) -> str | None:
    """Render one workbook cell as text (formulas stay unevaluated data)."""
    if cell is None:
        return None
    if isinstance(cell, bool):
        return "true" if cell else "false"
    text = str(cell).strip()
    return text if text != "" else None


def parse_file(file_name: str, data: bytes) -> ParsedFile:
    """Detect the format from the name (verifying content) and parse."""
    kind = detect_format(file_name, data)
    return parse_xlsx(data) if kind == "xlsx" else parse_csv(data)


def sanitize_cell(value: str) -> str:
    """Quote formula-triggering prefixes so spreadsheet apps show text (§23)."""
    if value[:1] in ("=", "+", "-", "@") or value[:1] in ("\t", "\r"):
        return "'" + value
    return value


def render_csv(header: list[str], rows: list[list[str]]) -> bytes:
    """Render an export/error CSV (UTF-8 BOM so Excel opens it correctly)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([sanitize_cell(cell) for cell in header])
    for row in rows:
        writer.writerow([sanitize_cell(cell) for cell in row])
    return "\ufeff".encode("utf-8") + buffer.getvalue().encode("utf-8")


def render_xlsx(header: list[str], rows: list[list[str]]) -> bytes:
    """Render an export XLSX (values only — no formulas are ever written)."""
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append([sanitize_cell(cell) for cell in header])
    for row in rows:
        sheet.append([sanitize_cell(cell) for cell in row])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
