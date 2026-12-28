"""Size, row and lifetime caps for import/export (issues #52, #223).

Every cap reads an environment variable so operators can tighten or loosen
it without a code change; the documented default applies when unset or
unparseable. The values are deliberately conservative: transfers run
inline in the request in v1 (the ``import_export.transfer_job`` row is the handoff
a worker pickup would claim for larger files), so a single request must
stay bounded in memory and time.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta


def _int_env(name: str, default: int) -> int:
    """Read a positive-int setting, falling back to ``default``."""
    try:
        value = int(os.getenv(name, str(default)).strip())
    except (ValueError, AttributeError):
        return default
    return value if value > 0 else default


#: Largest accepted upload (CSV or XLSX), bytes. The ``file_data`` check
#: constraint on ``import_export.transfer_job`` enforces the same bound in the DB.
MAX_UPLOAD_BYTES: int = _int_env("TRANSFER_MAX_UPLOAD_BYTES", 10 * 1024 * 1024)

#: Zip-bomb guard for XLSX: cap on the total uncompressed size of the
#: archive members, checked with :mod:`zipfile` before ``openpyxl`` parses.
MAX_XLSX_UNCOMPRESSED_BYTES: int = _int_env(
    "TRANSFER_MAX_XLSX_UNCOMPRESSED_BYTES", 64 * 1024 * 1024
)

#: Largest accepted archive member count (XLSX), a second zip-bomb guard.
MAX_XLSX_ARCHIVE_FILES: int = _int_env("TRANSFER_MAX_XLSX_ARCHIVE_FILES", 1000)

#: Largest accepted sheet dimensions. Anything bigger is rejected with a
#: message instead of being loaded into memory.
MAX_IMPORT_ROWS: int = _int_env("TRANSFER_MAX_IMPORT_ROWS", 10_000)
MAX_IMPORT_COLUMNS: int = _int_env("TRANSFER_MAX_IMPORT_COLUMNS", 100)

#: Rows shown (parsed, type-converted) in the preview response.
PREVIEW_ROWS: int = _int_env("TRANSFER_PREVIEW_ROWS", 10)

#: Rows dry-run validated in the preview (no writes, validation only).
DRY_RUN_ROWS: int = _int_env("TRANSFER_DRY_RUN_ROWS", 25)

#: Values of each number and date column that the preview shows as written and as read.
SAMPLE_VALUES: int = _int_env("TRANSFER_SAMPLE_VALUES", 4)

#: How many of them are values that can't be read, if a column has some.
UNREADABLE_SAMPLES: int = 2

#: Row ceiling for ``atomic=true`` imports (all-or-nothing in one
#: transaction). Larger atomic imports are rejected with a message.
ATOMIC_MAX_ROWS: int = _int_env("TRANSFER_ATOMIC_MAX_ROWS", 1_000)

#: Default/max rows for one export. One statement reads them all, so the
#: maximum has to fit into memory.
EXPORT_DEFAULT_ROWS: int = _int_env("TRANSFER_EXPORT_DEFAULT_ROWS", 5_000)
EXPORT_MAX_ROWS: int = _int_env("TRANSFER_EXPORT_MAX_ROWS", 20_000)

#: Largest generated file kept on the job row (error reports, exports).
#: The ``result_data`` check constraint enforces the same bound in the DB.
MAX_RESULT_BYTES: int = _int_env("TRANSFER_MAX_RESULT_BYTES", 25 * 1024 * 1024)

#: Rows kept in a downloadable error report (the summary still counts all).
ERROR_REPORT_MAX_ROWS: int = _int_env("TRANSFER_ERROR_REPORT_MAX_ROWS", 1_000)

#: Days until a finished job (and its stored files) expires.
RESULT_TTL_DAYS: int = _int_env("TRANSFER_RESULT_TTL_DAYS", 7)


def result_expiry() -> datetime:
    """When a job written now, and the files on its row, may be deleted."""
    return datetime.now(UTC) + timedelta(days=RESULT_TTL_DAYS)
