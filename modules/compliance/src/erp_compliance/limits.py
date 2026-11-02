"""Size, row and lifetime caps for compliance exports and anonymization (issue #71).

Every cap reads an environment variable so operators can tighten or loosen
it without a code change; the documented default applies when unset or
unparseable. Values are conservative: full exports run inline in the
request in v1 (the ``compliance.export_job`` row is the handoff a worker
pickup would claim for larger files), so a single request must stay
bounded in memory and time.
"""

from __future__ import annotations

import os


def _int_env(name: str, default: int) -> int:
    """Read a positive-int setting, falling back to ``default``."""
    try:
        value = int(os.getenv(name, str(default)).strip())
    except (ValueError, AttributeError):
        return default
    return value if value > 0 else default


#: Rows per keyset page when streaming entity tables (bounded memory).
EXPORT_CHUNK_ROWS: int = _int_env("COMPLIANCE_EXPORT_CHUNK_ROWS", 500)

#: Rows per page when enumerating anonymization scope ids.
SCOPE_PAGE_ROWS: int = _int_env("COMPLIANCE_SCOPE_PAGE_ROWS", 200)

#: Largest single attachment streamed into the export (larger ones are
#: listed in the manifest as skipped instead of exhausting disk).
MAX_ATTACHMENT_BYTES: int = _int_env("COMPLIANCE_MAX_ATTACHMENT_BYTES", 500 * 1024 * 1024)

#: Hard ceiling for one export ZIP (S3 single-put and local disk).
MAX_EXPORT_BYTES: int = _int_env("COMPLIANCE_MAX_EXPORT_BYTES", 4 * 1024**3)

#: Data-subject exports ride on the ``export_job`` row: the service
#: refuses payloads above this before writing, and the ``result_data``
#: SQL CHECK (10 MB, ``0001_init.sql``) is the non-configurable backstop
#: behind it. Keep this at or below that CHECK: above it every subject
#: export would fail at the database instead of with a clear 400.
SUBJECT_INLINE_MAX_BYTES: int = _int_env("COMPLIANCE_SUBJECT_INLINE_MAX_BYTES", 10 * 1024 * 1024)

#: Rows fetched at once from small non-id tables (roles, counters, ...).
EXTRA_TABLE_PAGE_ROWS: int = _int_env("COMPLIANCE_EXTRA_TABLE_PAGE_ROWS", 100_000)

#: Heavy compliance requests served at once per process (export run,
#: download, anonymization execute). Beyond this the route answers
#: 503 + Retry-After immediately instead of queueing behind the
#: engine pool, so one tenant's burst cannot stall the API for others.
MAX_CONCURRENT_REQUESTS: int = _int_env("COMPLIANCE_MAX_CONCURRENT_REQUESTS", 8)

#: Side-channel pool: its own connections so bookkeeping writes never
#: wait on the request pool (the round-3 deadlock) nor starve it.
#: Small on purpose: side operations are single short statements.
SIDE_POOL_MAX_SIZE: int = _int_env("COMPLIANCE_SIDE_POOL_MAX_SIZE", 8)

#: Fail fast when every side connection is busy instead of queueing
#: behind the engine pool (seconds); the caller retries on 503.
SIDE_POOL_ACQUIRE_TIMEOUT_S: int = _int_env("COMPLIANCE_SIDE_POOL_ACQUIRE_TIMEOUT_S", 10)

#: Presigned download URLs stay valid this long (seconds; short-lived).
DOWNLOAD_URL_TTL_SECONDS: int = _int_env("COMPLIANCE_DOWNLOAD_URL_TTL_SECONDS", 900)

#: S3 streaming read size (attachments are never loaded whole).
STREAM_CHUNK_BYTES: int = _int_env("COMPLIANCE_STREAM_CHUNK_BYTES", 65536)

#: Default export file retention (days); overridable per export at creation.
DEFAULT_RETENTION_DAYS: int = _int_env("COMPLIANCE_DEFAULT_RETENTION_DAYS", 7)

#: Anonymization preview tokens live this long (minutes).
PREVIEW_TTL_MINUTES: int = _int_env("COMPLIANCE_PREVIEW_TTL_MINUTES", 30)
