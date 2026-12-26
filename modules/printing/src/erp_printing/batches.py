"""Batch and list print jobs (issue #91, slice 1).

Single-document renders stay in :mod:`erp_printing.jobs`; this module owns
the many-document path: one PDF for many documents (``combined``), one PDF
per document as a ZIP (``zip``), and the current list view as a table
(``list``). All three pin permission-filtered snapshots at request time
(:mod:`erp_printing.prints`), run as worker jobs with progress
(``done_count``/``total``), and notify the requester best-effort through
``notifications.send`` (``fallback="skip"``).
"""

from __future__ import annotations

import io
import zipfile
from typing import Any, Final
from uuid import UUID

from erp_core.sdk import NOW, Lt, update
from erp_core.storage import S3Settings, attachment_key, get_s3_client, presigned_get_url

from erp_printing.pdf import PdfUnavailableError
from erp_printing.prints import PRINT_BATCH

__all__ = [
    "BATCH_CHUNK_SIZE",
    "BATCH_EVENT_TYPE",
    "MAX_BATCH_DOCUMENTS",
    "MAX_LIST_ROWS",
    "batch_result_key",
    "build_zip_bytes",
    "download_url_for_batch",
    "emit_batch_requested",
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


def build_zip_bytes(named_pdfs: list[tuple[str, bytes]]) -> bytes:
    """Pack one PDF per document into a ZIP (filenames already safe)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for filename, pdf in named_pdfs:
            archive.writestr(filename, pdf)
    return buffer.getvalue()
