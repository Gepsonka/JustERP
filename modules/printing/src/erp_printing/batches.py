"""Batch and list print jobs (issue #91, slice 1).

Single-document renders stay in :mod:`erp_printing.jobs`; this module owns
the many-document path: one PDF for many documents (``combined``), one PDF
per document as a ZIP (``zip``), and the current list view as a table
(``list``). All three pin permission-filtered snapshots at request time,
run as worker jobs with progress (``done_count``/``total``), and notify
the requester best-effort through ``notifications.send`` (``fallback="skip"``).
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.sdk import (
    NOW,
    Column,
    Increment,
    Lt,
    Table,
    audit_table,
    register_document_rules,
    update,
)
from erp_core.storage import S3Settings, attachment_key, get_s3_client, presigned_get_url

from erp_printing.pdf import PdfUnavailableError

__all__ = [
    "BATCH_CHUNK_SIZE",
    "BATCH_EVENT_TYPE",
    "MAX_BATCH_DOCUMENTS",
    "MAX_LIST_ROWS",
    "BatchState",
    "batch_result_key",
    "claim_batch",
    "download_url_for_batch",
    "emit_batch_requested",
    "fail_batch",
    "finish_batch",
    "update_batch_progress",
    "upload_result_bytes",
]

#: Outbox event that wakes the worker for a queued batch/list job.
BATCH_EVENT_TYPE: Final[str] = "printing.batch_requested"

#: A list print beyond this is rejected with a clear 400 (narrow filters).
MAX_LIST_ROWS: Final[int] = 500

#: A batch beyond this is rejected with a clear 400 (split the selection).
MAX_BATCH_DOCUMENTS: Final[int] = 500

#: Worker renders this many snapshots per chunk (bounded memory).
BATCH_CHUNK_SIZE: Final[int] = 50


@dataclass(frozen=True, slots=True)
class BatchState:
    """One ``printing.print_batch`` row as the worker sees it."""

    id: UUID
    tenant_id: UUID
    status: str
    entity_key: str
    format_id: UUID | None
    format_version: int
    mode: str
    total: int
    done_count: int
    document_ids: list[UUID]
    list_params: dict[str, Any]
    snapshots: list[dict[str, Any]]
    list_columns: list[str]
    requested_by: UUID | None


def batch_result_key(tenant_id: UUID, batch_id: UUID, *, suffix: str) -> str:
    """Tenant-namespaced object key for a finished batch result."""
    return attachment_key(str(tenant_id), "printing", str(batch_id), f"batch.{suffix}")


def upload_result_bytes(
    settings: S3Settings,
    key: str,
    data: bytes,
    *,
    content_type: str,
) -> None:
    """PUT finished batch bytes (PDF or ZIP) to S3."""
    if not settings.endpoint_url or not settings.bucket:
        raise PdfUnavailableError(
            "PDF storage is not configured (S3_ENDPOINT_URL/S3_BUCKET are empty):"
            " the batch render cannot be stored."
        )
    client = get_s3_client(settings)
    client.put_object(Bucket=settings.bucket, Key=key, Body=data, ContentType=content_type)


def download_url_for_batch(settings: S3Settings, key: str, *, expires_in: int = 3600) -> str:
    """Presigned GET URL for a finished batch result."""
    client = get_s3_client(settings)
    return presigned_get_url(client, settings.bucket, key, expires_in=expires_in)


async def emit_batch_requested(connection: Any, *, tenant_id: UUID, batch_id: UUID) -> UUID:
    """Emit the wake-up event for a queued batch (same transaction)."""
    from erp_core.outbox import emit_event

    return await emit_event(
        connection,
        tenant_id=tenant_id,
        event_type=BATCH_EVENT_TYPE,
        payload={"batch_id": str(batch_id)},
        entity_key="printing.PrintBatch",
        document_id=batch_id,
    )


def _coerce_snapshots(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        raw = parsed
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _coerce_uuids(raw: Any) -> list[UUID]:
    out: list[UUID] = []
    for item in raw or []:
        try:
            out.append(item if isinstance(item, UUID) else UUID(str(item)))
        except ValueError:
            continue
    return out


PRINT_BATCH: Final = Table(
    "printing.print_batch",
    columns=(
        "name",
        "entity_key",
        "format_id",
        "format_version",
        "mode",
        "status",
        "total",
        "done_count",
        "document_ids",
        "list_params",
        "document_snapshots",
        "list_columns",
        "result_key",
        "result_size",
        "result_mime",
        "error",
        "finished_at",
        "requested_by",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
# Not an entity, but document-shaped: it keeps the kernel's draft-only
# delete and version bump the platform triggers gave it (issue #358).
register_document_rules(PRINT_BATCH, lifecycle=True, version=True)
# A batch is no metadata entity: audit it explicitly, as every entity table is.
audit_table(PRINT_BATCH)


async def claim_batch(connection: Any, *, batch_id: UUID, tenant_id: UUID) -> BatchState | None:
    """Claim a queued batch (``queued`` -> ``rendering``); ``None`` if taken."""
    row = await update(
        connection,
        PRINT_BATCH,
        batch_id,
        {"status": "rendering", "modified_at": NOW, "version": Increment(1)},
        where={"status": "queued", "deleted_at": None},
        tenant_id=tenant_id,
    )
    if row is None:
        return None
    raw_params = row["list_params"]
    if isinstance(raw_params, str):
        try:
            list_params: dict[str, Any] = json.loads(raw_params)
        except json.JSONDecodeError:
            list_params = {}
    elif isinstance(raw_params, dict):
        list_params = dict(raw_params)
    else:
        list_params = {}
    raw_columns = row["list_columns"]
    if isinstance(raw_columns, str):
        try:
            parsed_columns = json.loads(raw_columns)
        except json.JSONDecodeError:
            parsed_columns = []
    else:
        parsed_columns = raw_columns or []
    list_columns = [str(name) for name in parsed_columns if isinstance(name, str)]
    return BatchState(
        id=row["id"],
        tenant_id=row["tenant_id"],
        status=row["status"],
        entity_key=str(row["entity_key"]),
        format_id=row["format_id"],
        format_version=int(row["format_version"] or 1),
        mode=str(row["mode"]),
        total=int(row["total"] or 0),
        done_count=int(row["done_count"] or 0),
        document_ids=_coerce_uuids(row["document_ids"]),
        list_params=list_params,
        snapshots=_coerce_snapshots(row["document_snapshots"]),
        list_columns=list_columns,
        requested_by=row["requested_by"],
    )


async def update_batch_progress(
    connection: Any, *, batch_id: UUID, tenant_id: UUID, done_count: int
) -> None:
    """Advance the progress counter (called per chunk; never moves backwards)."""
    await update(
        connection,
        PRINT_BATCH,
        batch_id,
        {"done_count": done_count, "modified_at": NOW},
        where={"status": "rendering", "done_count": Lt(done_count)},
        tenant_id=tenant_id,
    )


async def finish_batch(
    connection: Any,
    *,
    batch_id: UUID,
    tenant_id: UUID,
    result_key: str,
    result_size: int,
    result_mime: str,
) -> None:
    """Mark a claimed batch done with its stored file."""
    await update(
        connection,
        PRINT_BATCH,
        batch_id,
        {
            "status": "done",
            "result_key": result_key,
            "result_size": result_size,
            "result_mime": result_mime,
            "done_count": Column("total"),
            "finished_at": NOW,
            "modified_at": NOW,
            "version": Increment(1),
        },
        where={"status": "rendering"},
        tenant_id=tenant_id,
    )


async def fail_batch(connection: Any, *, batch_id: UUID, tenant_id: UUID, error: str) -> None:
    """Mark a claimed batch failed with the (truncated) error."""
    await update(
        connection,
        PRINT_BATCH,
        batch_id,
        {
            "status": "failed",
            "error": error[:2000],
            "finished_at": NOW,
            "modified_at": NOW,
            "version": Increment(1),
        },
        where={"status": "rendering"},
        tenant_id=tenant_id,
    )


def build_zip_bytes(named_pdfs: list[tuple[str, bytes]]) -> bytes:
    """Pack one PDF per document into a ZIP (filenames already safe)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for filename, pdf in named_pdfs:
            archive.writestr(filename, pdf)
    return buffer.getvalue()
