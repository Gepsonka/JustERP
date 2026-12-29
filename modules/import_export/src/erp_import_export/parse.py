"""CSV/XLSX parsing and export sanitizing for transfers (issues #52, #223).

Security notes (each has a test):

* **Formula injection.** Exported cells that a spreadsheet app would run as
  a formula get a single quote in front (:func:`~erp_core.sdk.files.safe_cell`);
  negative numbers stay numbers. Uploaded values are data and are
  never evaluated — ``openpyxl`` loads with ``data_only=True`` (cached
  values only) and nothing here executes a formula.
* **Zip bombs / XML attacks in XLSX.** The archive is inspected with
  :mod:`zipfile` before ``openpyxl`` touches it: total uncompressed size
  and member count are capped. ``defusedxml`` refuses entities, which
  would grow after that check; without it no workbook is read.
* **Content sniffing.** The extension picks the parser, but the content is
  verified too: CSV must decode as text, XLSX must start with the ZIP
  magic and open as a workbook. A renamed file fails with a 400, not a
  traceback.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import warnings
import zipfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING, Any, Literal

from erp_core import errors
from erp_core.sdk.files import plain_cell, safe_cell
from erp_core.sdk.written import csv_delimiter

from erp_import_export import limits
from erp_import_export.cells import Cell, as_text, workbook_cell

if TYPE_CHECKING:
    from erp_import_export.workbook import SheetCell

logger = logging.getLogger(__name__)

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


def refused(
    problem: str, code: str, said: str, *, fields: Iterable[str] = ("file",), **params: Any
) -> errors.ValidationError:
    """A 400 about a whole file. People read the text of ``code``, programs the rest."""
    return errors.ValidationError(
        f"Invalid file: {problem}",
        code=f"import_export.error.{code}",
        params=params,
        field_errors=[{"field": field, "message": said} for field in fields],
    )


def detect_format(file_name: str, data: bytes) -> TransferFormat:
    """Pick the parser from the extension, then verify the content magic."""
    lowered = (file_name or "").lower()
    if lowered.endswith(".csv"):
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            said = "CSV must be UTF-8 encoded"
            raise refused(f"{file_name!r}: {said}", "not_utf8", said) from exc
        return "csv"
    if lowered.endswith((".xlsx", ".xlsm")):
        if not data.startswith(b"PK\x03\x04"):
            raise refused(
                f"{file_name!r} is not an XLSX file (ZIP magic missing)",
                "no_workbook",
                "not an XLSX file",
            )
        return "xlsx"
    said = "expected a .csv or .xlsx file"
    raise refused(f"{file_name!r}: {said}", "file_type", said)


def _check_dimensions(columns: list[str], row_count: int) -> None:
    limit = limits.MAX_IMPORT_COLUMNS
    if len(columns) > limit:
        raise refused(
            f"{len(columns)} columns, at most {limit}",
            "too_many_columns",
            f"at most {limit} columns",
            count=len(columns),
            limit=limit,
        )
    if row_count > limits.MAX_IMPORT_ROWS:
        raise _too_many_rows()


def _too_many_rows() -> errors.ValidationError:
    limit = limits.MAX_IMPORT_ROWS
    return refused(f"more than {limit} rows", "too_many_rows", f"at most {limit} rows", limit=limit)


def _can_be_stored(text: str) -> bool:
    """Postgres takes neither a NUL character nor half of a surrogate pair."""
    return re.search("[\x00\ud800-\udfff]", text) is None


def _check_headers(columns: list[str]) -> None:
    for position, name in enumerate(columns, start=1):
        if not _can_be_stored(name):
            readable = "".join(filter(_can_be_stored, name)).strip()
            raise refused(
                f"the header of column {position} ({readable!r}) has a character"
                " that cannot be stored",
                "heading",
                "column header has a character that cannot be stored",
                fields=[f"column_{position}"],
                position=str(position),
                column=readable,
            )
    blanks = [str(index + 1) for index, name in enumerate(columns) if not name.strip()]
    if blanks:
        raise refused(
            f"blank column header(s) at position(s) {', '.join(blanks)}",
            "blank_heading",
            "column header must not be blank",
            fields=[f"column_{position}" for position in blanks],
            positions=", ".join(blanks),
        )
    duplicates = sorted(name for name, count in Counter(columns).items() if count > 1)
    if duplicates:
        raise refused(
            f"duplicate column header(s): {', '.join(duplicates)}",
            "same_heading",
            "duplicate column header",
            fields=duplicates,
            columns=", ".join(duplicates),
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
        raise refused(str(exc), "no_csv", str(exc)) from exc
    parsed = _table(
        "csv", [(number, [plain_cell(cell) or None for cell in row]) for number, row in grid]
    )
    parsed.delimiter = delimiter
    return parsed


def _table(kind: TransferFormat, grid: list[tuple[int, list[Cell | None]]]) -> ParsedFile:
    """The headings in the first row of ``grid`` and the rows below them."""
    if not grid:
        raise refused("no header row found", "empty", "no header row found")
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
    except (zipfile.BadZipFile, NotImplementedError, UnicodeDecodeError) as exc:
        said = "not a readable XLSX archive"
        raise refused(said, "no_workbook", said) from exc
    with archive:
        members = archive.infolist()
        if len(members) > limits.MAX_XLSX_ARCHIVE_FILES:
            raise refused(
                f"{len(members)} archive members, at most {limits.MAX_XLSX_ARCHIVE_FILES}",
                "unpacked_too_large",
                "archive has too many members",
            )
        uncompressed = sum(member.file_size for member in members)
        if uncompressed > limits.MAX_XLSX_UNCOMPRESSED_BYTES:
            raise refused(
                f"XLSX uncompressed size exceeds {limits.MAX_XLSX_UNCOMPRESSED_BYTES} bytes",
                "unpacked_too_large",
                "XLSX uncompressed size too large",
            )


def parse_xlsx(data: bytes) -> ParsedFile:
    """Parse the open worksheet (cached formula values only)."""
    # openpyxl takes long to load, and few processes read a workbook. Outside of the
    # `try`: without it, or without what makes it safe, no file is at fault.
    from erp_import_export.workbook import filled_rows

    _guard_xlsx_archive(data)
    try:
        with warnings.catch_warnings():
            # One for every impossible date, which its row reports anyway.
            warnings.filterwarnings("ignore", module="openpyxl")
            grid = _xlsx_grid(filled_rows(data))
    except errors.ValidationError:
        raise
    except Exception as exc:
        # Not the text of the error, which can quote the file.
        logger.warning("import: a workbook can't be read: %s", type(exc).__name__)
        said = "not a readable XLSX workbook"
        raise refused(said, "no_workbook", said) from exc
    return _table("xlsx", grid)


def _xlsx_grid(rows: Iterable[tuple[int, list[SheetCell]]]) -> list[tuple[int, list[Cell | None]]]:
    grid: list[tuple[int, list[Cell | None]]] = []
    for number, record in rows:
        # A row that is wider than any import fails, and need not be wider still.
        cells = _xlsx_row(record, limits.MAX_IMPORT_COLUMNS + 1 if grid else None)
        if cells:
            grid.append((number, cells))
        if len(grid) > limits.MAX_IMPORT_ROWS + 1:
            break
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
