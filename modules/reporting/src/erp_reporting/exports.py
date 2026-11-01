"""Long reports and exports as jobs (issue #53, ARCHITECTURE.md §18).

Runs above a row/time threshold — and every export (CSV, XLSX; PDF
through the printing feature) — execute as worker jobs: the API creates
a ``reporting.report_run`` row plus an outbox wake-up event in the same
transaction, the worker renders the file into S3-compatible storage
under the tenant prefix, and the requester polls the status endpoint
for a short-lived download link. A completion notification goes through
``ctx.features`` (``notifications.send``, ``fallback="skip"``), so the
reporting module never imports the notifications module (§9.12).

Results are NOT cached across callers in this slice: a correct cache
key must include everything that changes the visible rows (tenant,
user, roles, record-rule digest), and when in doubt we do not cache
(the extension point is ``cache_key_for`` below, documented in the
authoring guide). Each run executes live with the REQUESTER's
permissions — record rules apply exactly as in the interactive run.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.storage import (
    S3Settings,
    get_s3_client,
    presigned_get_url,
    s3_settings_from_env,
)

__all__ = [
    "EXPORT_EVENT_TYPE",
    "EXPORT_MAX_ROWS",
    "RUN_INLINE_ROW_THRESHOLD",
    "ExportFile",
    "cache_key_for",
    "download_url_for_run",
    "export_storage_key",
    "render_csv",
    "render_xlsx",
    "upload_result_bytes",
]

#: Custom outbox event that wakes the worker for a queued export/run.
#: Custom events route to the ``default`` queue (§13.3); the runner
#: dedupes redeliveries by the outbox row id (``event_id``).
EXPORT_EVENT_TYPE: Final = "reporting.export_requested"  # type: ignore[name-defined]

#: Hard cap for any export file (server-side, §18 performance).
EXPORT_MAX_ROWS = 25_000

#: Table runs at or below this size answer inline; anything larger — and
#: every export — becomes a job row the caller polls.
RUN_INLINE_ROW_THRESHOLD = 500

#: Read replicas are the documented home for heavy reports (§24): the
#: setting extension point the authoring guide describes. The engine
#: reads it like ``REPORTING_READ_REPLICA_URL`` when present and falls
#: back to the request transaction otherwise. No replica is wired in
#: this slice (out of scope: read-replica routing).
READ_REPLICA_SETTING = "reporting.read_replica_url"


@dataclass(frozen=True, slots=True)
class ExportFile:
    """Rendered export bytes plus the download filename."""

    data: bytes
    filename: str
    content_type: str


def cache_key_for(
    *,
    report_ref: str,
    params: dict[str, Any],
    tenant_id: UUID,
    user_id: UUID,
    roles: tuple[str, ...],
    record_digest: str,
) -> str:
    """Extension point for result caching (no caching wired in this slice).

    A future cache may key on this string ONLY because it folds in
    everything that changes the visible rows: the report, its
    parameters, and the full caller visibility (tenant, user, roles,
    record-rule digest). When in doubt, do not cache.
    """
    import hashlib
    import json

    canonical = json.dumps(
        {
            "report": report_ref,
            "params": params,
            "tenant_id": str(tenant_id),
            "user_id": str(user_id),
            "roles": sorted(roles),
            "record_digest": record_digest,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_csv(columns: list[str], rows: list[dict[str, Any]]) -> ExportFile:
    """Render report rows as CSV (formula-injection safe, UTF-8 BOM)."""
    buffer = io.StringIO()
    buffer.write("﻿")
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_csv_cell(row.get(column)) for column in columns])
    data = buffer.getvalue().encode("utf-8")
    return ExportFile(data=data, filename="report.csv", content_type="text/csv")


#: Cell prefixes that make spreadsheet apps evaluate text as a formula.
_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@")

#: Whitespace a formula can hide behind (tab/CR prefix bypasses a
#: first-character check, so the stripped head is inspected too).
_FORMULA_WHITESPACE: str = " \t\r\n"


def _looks_like_formula(text: str) -> bool:
    """True when spreadsheet apps would evaluate ``text`` as a formula."""
    if text[:1] in _FORMULA_PREFIXES:
        return True
    return text[:1] in _FORMULA_WHITESPACE and text.lstrip(_FORMULA_WHITESPACE)[:1] in (
        _FORMULA_PREFIXES
    )


def _csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection (issue #52 pattern).

    Cells starting with ``=``, ``+``, ``-`` or ``@`` — including behind
    a space/tab/CR prefix — are prefixed with a single quote so
    Excel/Sheets never evaluate report text as formulas.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    text = str(value)
    if _looks_like_formula(text):
        return "'" + text
    return text


def render_xlsx(columns: list[str], rows: list[dict[str, Any]]) -> ExportFile:
    """Render report rows as XLSX (openpyxl; the module dependency)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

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
            if isinstance(value, str) and _looks_like_formula(value):
                # NOTE: the quote marker plus ``quotePrefix`` keeps the
                # cell a plain string: Excel shows the text and never
                # evaluates it (openpyxl would otherwise store a live
                # formula, ``data_type == 'f'``).
                cell.value = "'" + value
                cell.quotePrefix = True
            else:
                cell.value = value
    for index in range(1, len(columns) + 1):
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = 22
    buffer = io.BytesIO()
    workbook.save(buffer)
    return ExportFile(
        data=buffer.getvalue(),
        filename="report.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _xlsx_cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool | int | float):
        return value
    return str(value)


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
    client = get_s3_client(settings)
    client.put_object(Bucket=settings.bucket, Key=key, Body=data, ContentType=content_type)


def download_url_for_run(
    settings: S3Settings, key: str, *, filename: str, content_type: str
) -> str:
    """Presigned GET URL for a finished report file (returned, never bytes)."""
    client = get_s3_client(settings)
    return presigned_get_url(
        client,
        settings.bucket,
        key,
        expires_in=3600,
        content_type=content_type,
        download_filename=filename,
    )


def storage_configured() -> bool:
    """Availability probe for ``reporting.export``: finished files need S3."""
    settings = s3_settings_from_env()
    return bool(settings.endpoint_url and settings.bucket)
