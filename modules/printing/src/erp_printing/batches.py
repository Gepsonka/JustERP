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
    "MAX_BATCH_DOCUMENTS",
    "MAX_LIST_ROWS",
    "build_zip_bytes",
    "most_rows_in_time",
    "update_batch_progress",
]

#: A list print beyond this is rejected with a clear 400 (narrow filters).
MAX_LIST_ROWS: Final[int] = 500

#: A batch beyond this is rejected with a clear 400 (split the selection).
MAX_BATCH_DOCUMENTS: Final[int] = 500

#: What a batch takes on a slow server, by its documents and their table rows:
#: invoices of 1,000 lines took as long there, and a third of it on a fast one.
_SECONDS_PER_DOCUMENT: Final = 0.4
_SECONDS_PER_ROW: Final = 0.01
#: A batch must fit into this, well below the limit of an attempt (800 s).
_MOST_SECONDS: Final = 500.0

#: Worker renders this many snapshots per chunk (bounded memory).
BATCH_CHUNK_SIZE: Final[int] = 50


def most_rows_in_time(documents: int) -> int:
    """How many table rows ``documents`` may have together to be printed in time.

    Better refused at once than given up after minutes, while others wait.
    """
    return int((_MOST_SECONDS - documents * _SECONDS_PER_DOCUMENT) / _SECONDS_PER_ROW)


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
