"""Long reports and exports as jobs (issue #53, ARCHITECTURE.md §18).

Interactive runs answer inline within the server-side caps; every
export (CSV, XLSX) executes as a worker job (PDF is rejected at
enqueue until it is wired): the API creates
a ``reporting.report_run`` row plus an outbox wake-up event in the same
transaction, the worker renders the file into S3-compatible storage
under the tenant prefix, and the requester polls the status endpoint
for a short-lived download link. A completion notification goes through
``ctx.features`` (``notifications.send``, ``fallback="skip"``), so the
reporting module never imports the notifications module (§9.12).

Results are NOT cached across callers in this slice: a correct cache
key must include everything that changes the visible rows (tenant,
user, roles, record-rule digest), and when in doubt we do not cache.
Each run executes live with the REQUESTER's permissions — record
rules apply exactly as in the interactive run.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core.sdk.files import safe_cell
from erp_core.storage import (
    S3Settings,
    get_s3_client,
    presigned_get_url,
)

__all__ = [
    "CONTENT_TYPES",
    "EXPORT_EVENT_TYPE",
    "EXPORT_MAX_ROWS",
    "LINK_SECONDS",
    "ExportFile",
    "decimal_text",
    "delete_result_files",
    "download_url_for_run",
    "export_storage_key",
    "render_csv",
    "render_xlsx",
    "upload_result_bytes",
]

#: Download filenames and content types by run format (single source).
CONTENT_TYPES: dict[str, tuple[str, str]] = {
    "csv": ("report.csv", "text/csv"),
    "xlsx": (
        "report.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    "pdf": ("report.pdf", "application/pdf"),
}

#: Custom outbox event that wakes the worker for a queued export/run.
#: Custom events route to the ``default`` queue (§13.3); the runner
#: dedupes redeliveries by the outbox row id (``event_id``).
EXPORT_EVENT_TYPE: Final = "reporting.export_requested"

#: How long a download link works. The page asks for one per click, and nothing
#: can take it back: not signing out, not losing access.
LINK_SECONDS: Final = 300

#: So long the storage may say nothing before a call is given up; the job tries again.
_SILENCE_SECONDS: Final = 30.0

#: Hard cap for any export file (server-side, §18 performance).
EXPORT_MAX_ROWS = 25_000


@dataclass(frozen=True, slots=True)
class ExportFile:
    """Rendered export bytes plus the download filename."""

    data: bytes
    filename: str
    content_type: str


def render_csv(columns: list[str], rows: list[dict[str, Any]]) -> ExportFile:
    """Render report rows as CSV (formula-injection safe, UTF-8 BOM)."""
    buffer = io.StringIO()
    buffer.write("\ufeff")  # UTF-8 BOM so Excel detects the encoding
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_csv_cell(row.get(column)) for column in columns])
    data = buffer.getvalue().encode("utf-8")
    return ExportFile(data=data, filename="report.csv", content_type="text/csv")


def decimal_text(value: Decimal) -> str:
    """All digits of an amount, never ``1E-7``."""
    return format(value, "f")


def _csv_cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, Decimal):
        value = decimal_text(value)
    return safe_cell(str(value))


def render_xlsx(columns: list[str], rows: list[dict[str, Any]]) -> ExportFile:
    """Render report rows as XLSX (openpyxl; the module dependency)."""
    from openpyxl import Workbook  # type: ignore[import-untyped]
    from openpyxl.styles import Font, PatternFill  # type: ignore[import-untyped]

    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="333333", end_color="333333", fill_type="solid")
    for index, column in enumerate(columns, start=1):
        cell = sheet.cell(row=1, column=index, value=column)
        cell.font = header_font
        cell.fill = header_fill
    for row_index, row in enumerate(rows, start=2):
        for col_index, column in enumerate(columns, start=1):
            cell = sheet.cell(row=row_index, column=col_index)
            value = _xlsx_cell(row.get(column))
            if isinstance(value, str) and safe_cell(value) != value:
                # NOTE: the quote marker plus ``quotePrefix`` keeps the
                # cell a plain string: Excel shows the text and never
                # evaluates it (openpyxl would otherwise store a live
                # formula, ``data_type == 'f'``).
                cell.value = safe_cell(value)
                cell.quotePrefix = True
            else:
                cell.value = value
                if isinstance(value, Decimal) and (places := _places(value)):
                    cell.number_format = "0." + "0" * places
    for index in range(1, len(columns) + 1):
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = 22
    buffer = io.BytesIO()
    workbook.save(buffer)
    return ExportFile(
        data=buffer.getvalue(),
        filename="report.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


#: How many digits of a number a spreadsheet keeps.
_XLSX_DIGITS: Final = 15


def _xlsx_cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Decimal) and _digits(value) > _XLSX_DIGITS:
        return decimal_text(value)  # Text is exact, the number would become another one.
    if isinstance(value, bool | int | float | Decimal):
        return value
    return str(value)


def _digits(value: Decimal) -> int:
    return len("".join(map(str, value.as_tuple().digits)).strip("0"))


def _places(value: Decimal) -> int:
    """The decimals of a number, as many as a spreadsheet can show."""
    exponent = value.as_tuple().exponent
    return min(max(-exponent, 0), 30) if isinstance(exponent, int) else 0


def export_storage_key(tenant_id: UUID, run_id: UUID, suffix: str) -> str:
    """Tenant-namespaced object key for a finished report file (§20)."""
    return f"reporting/{tenant_id}/{run_id}.{suffix}"


def upload_result_bytes(settings: S3Settings, key: str, data: bytes, *, content_type: str) -> None:
    """PUT finished report bytes to the configured S3 endpoint."""
    if not settings.endpoint_url or not settings.bucket:
        raise RuntimeError(
            "Report storage is not configured (S3_ENDPOINT_URL/S3_BUCKET are empty):"
            " the export cannot be stored."
        )
    client = get_s3_client(settings, timeout_seconds=_SILENCE_SECONDS)
    client.put_object(Bucket=settings.bucket, Key=key, Body=data, ContentType=content_type)


def delete_result_files(settings: S3Settings, keys: Sequence[str]) -> dict[str, str]:
    """Delete report files, up to 1000; return the refused keys with the reason.

    A key without a file is no error.
    """
    client = get_s3_client(settings, timeout_seconds=_SILENCE_SECONDS)
    answer = client.delete_objects(
        Bucket=settings.bucket,
        Delete={"Objects": [{"Key": key} for key in keys], "Quiet": True},
    )
    return {error["Key"]: str(error.get("Code", "?")) for error in answer.get("Errors", [])}


def download_url_for_run(
    settings: S3Settings, key: str, *, filename: str, content_type: str
) -> str:
    """Presigned GET URL for a finished report file (returned, never bytes)."""
    client = get_s3_client(settings)
    return presigned_get_url(
        client,
        settings.bucket,
        key,
        expires_in=LINK_SECONDS,
        content_type=content_type,
        download_filename=filename,
    )
