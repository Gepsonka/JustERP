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

from erp_printing.prints import PRINT_BATCH

__all__ = [
    "BATCH_CHUNK_SIZE",
    "BATCH_EVENT_TYPE",
    "MAX_BATCH_DOCUMENTS",
    "MAX_LIST_ROWS",
    "build_zip_bytes",
    "emit_batch_requested",
    "update_batch_progress",
]

#: Outbox event that wakes the worker for a queued batch/list job.
BATCH_EVENT_TYPE: Final[str] = "printing.batch_requested"

#: A list print beyond this is rejected with a clear 400 (narrow filters).
MAX_LIST_ROWS: Final[int] = 500

#: A batch beyond this is rejected with a clear 400 (split the selection).
MAX_BATCH_DOCUMENTS: Final[int] = 500

#: Worker renders this many snapshots per chunk (bounded memory).
BATCH_CHUNK_SIZE: Final[int] = 50


async def emit_batch_requested(connection: Any, *, tenant_id: UUID, batch_id: UUID) -> UUID:
    """Emit the wake-up event for a queued batch (same transaction)."""
    from erp_core.outbox import emit_event

    return await emit_event(
        connection,
        tenant_id=tenant_id,
        event_type=BATCH_EVENT_TYPE,
        payload={"batch_id": str(batch_id)},
        records=(),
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
