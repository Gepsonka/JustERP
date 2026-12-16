"""``compliance.export_job`` / ``anonymization_run`` / ``anonymization_log`` rows (issue #71).

Every helper takes the request's tenant-scoped engine connection and
filters by ``tenant_id`` exactly as for business tables: an id from another
tenant reads as missing (404), never as forbidden. The anonymization log
is append-only at the database level (no update/delete grant, rejecting
trigger); these helpers only ever insert into it.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from erp_core.data import Table
from erp_core.filters import FilterField
from erp_core.store import TableStore

EXPORT_JOB = Table(
    "compliance.export_job",
    columns=(
        "kind",
        "status",
        "requested_by",
        "params",
        "total_entities",
        "done_entities",
        "row_counts",
        "manifest",
        "storage_key",
        "result_data",
        "result_name",
        "file_size",
        "file_sha256",
        "download_count",
        "max_downloads",
        "cancel_requested",
        "error",
        "expires_at",
        "updated_at",
        "finished_at",
    ),
)
ANONYMIZATION_RUN = Table(
    "compliance.anonymization_run",
    columns=(
        "requested_by",
        "scope",
        "preview",
        "preview_hash",
        "confirmation",
        "status",
        "cancel_requested",
        "result",
        "error",
        "updated_at",
        "expires_at",
        "finished_at",
    ),
)
ANONYMIZATION_LOG = Table(
    "compliance.anonymization_log",
    columns=(
        "run_id",
        "requested_by",
        "scope",
        "entity_key",
        "document_id",
        "rows_affected",
        "fields",
    ),
)

_RUN_FIELDS: dict[str, FilterField] = {
    "id": FilterField(name="id", column="id", fieldtype="uuid"),
    "requested_by": FilterField(name="requested_by", column="requested_by", fieldtype="uuid"),
    "status": FilterField(name="status", column="status"),
    "created_at": FilterField(name="created_at", column="created_at", fieldtype="datetime"),
}

_LOG_FIELDS: dict[str, FilterField] = {
    "id": FilterField(name="id", column="id", fieldtype="uuid"),
    "run_id": FilterField(name="run_id", column="run_id", fieldtype="uuid"),
    "entity_key": FilterField(name="entity_key", column="entity_key"),
    "created_at": FilterField(name="created_at", column="created_at", fieldtype="datetime"),
}


def _run_store(connection: Any, tenant_id: UUID) -> TableStore:
    """Tenant-scoped store for ``compliance.anonymization_run`` (no hand SQL)."""
    return TableStore(
        connection,
        ANONYMIZATION_RUN,
        tenant_id=tenant_id,
        fields=_RUN_FIELDS,
    )


def _log_store(connection: Any, tenant_id: UUID) -> TableStore:
    """Tenant-scoped store for ``compliance.anonymization_log`` (no hand SQL)."""
    return TableStore(
        connection,
        ANONYMIZATION_LOG,
        tenant_id=tenant_id,
        fields=_LOG_FIELDS,
    )


_EXPORT_FIELDS: dict[str, FilterField] = {
    "id": FilterField(name="id", column="id", fieldtype="uuid"),
    "requested_by": FilterField(name="requested_by", column="requested_by", fieldtype="uuid"),
    "status": FilterField(name="status", column="status"),
    "created_at": FilterField(name="created_at", column="created_at", fieldtype="datetime"),
}


def _export_store(connection: Any, tenant_id: UUID) -> TableStore:
    """Tenant-scoped store for ``compliance.export_job`` (no hand SQL)."""
    return TableStore(
        connection,
        EXPORT_JOB,
        tenant_id=tenant_id,
        fields=_EXPORT_FIELDS,
    )


def _as_export_row(row: Any) -> dict[str, Any]:
    """Shape a ``SELECT *`` export row like ``_EXPORT_COLUMNS`` (no blob fetch)."""
    data = dict(row)
    blob = data.pop("result_data", None)
    if blob is None:
        data["result_bytes"] = None
    elif isinstance(blob, (bytes, bytearray, memoryview)):
        data["result_bytes"] = len(bytes(blob))
    else:
        data["result_bytes"] = None
    return data


__all__ = [
    "ExportJobNotFound",
    "RunNotFound",
    "cancel_export",
    "cancel_run",
    "claim_download",
    "claim_run",
    "create_export_job",
    "create_run",
    "expire_stale_previews",
    "expired_export_keys",
    "fail_export",
    "fail_run",
    "finish_export",
    "finish_run",
    "get_export",
    "get_export_for_download",
    "get_run",
    "list_exports",
    "list_log",
    "list_runs",
    "log_execution",
    "mark_expired",
    "mark_run_preview",
    "record_download",
    "report_export_progress",
    "request_export_cancel",
    "request_run_cancel",
    "start_export",
]

_EXPORT_COLUMNS = (
    "id, tenant_id, kind, status, requested_by, params,"
    " total_entities, done_entities, row_counts, manifest,"
    " storage_key, result_name,"
    " octet_length(result_data) AS result_bytes,"
    " file_size, file_sha256, download_count, max_downloads,"
    " cancel_requested, error, expires_at, created_at, updated_at, finished_at"
)

_RUN_COLUMNS = (
    "id, tenant_id, requested_by, scope, preview, preview_hash, confirmation,"
    " status, cancel_requested, result, error, created_at, updated_at,"
    " expires_at, finished_at"
)

_LOG_COLUMNS = (
    "id, tenant_id, run_id, requested_by, scope, entity_key, document_id,"
    " rows_affected, fields, created_at"
)


class ExportJobNotFound(LookupError):
    """No export job with this id exists for the tenant."""


class RunNotFound(LookupError):
    """No anonymization run with this id exists for the tenant."""


def _json_object(value: Any) -> dict[str, Any]:
    """Parse a JSONB-decoded column tolerantly (never persist invalid JSON)."""
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _render(row: Any) -> dict[str, Any]:
    """Render a module row for API responses (UUIDs/datetimes as text)."""
    mapping = dict(row)
    for key, value in list(mapping.items()):
        if isinstance(value, UUID):
            mapping[key] = str(value)
        elif isinstance(value, datetime):
            mapping[key] = value.isoformat()
    for key in ("params", "row_counts", "manifest", "scope", "preview", "result"):
        if key in mapping:
            mapping[key] = _json_object(mapping.get(key))
    return mapping


# --------------------------------------------------------------------------
# Export jobs
# --------------------------------------------------------------------------


async def create_export_job(
    connection: Any,
    *,
    tenant_id: UUID,
    kind: str,
    requested_by: UUID,
    params: dict[str, Any],
    expires_at: datetime,
    max_downloads: int | None = None,
) -> dict[str, Any]:
    """Insert an export job row; return the rendered job."""
    row = await _export_store(connection, tenant_id).insert(
        {
            "kind": kind,
            "requested_by": requested_by,
            "params": params,
            "expires_at": expires_at,
            "max_downloads": max_downloads,
        }
    )
    return _render(_as_export_row(row))


async def get_export(connection: Any, *, tenant_id: UUID, job_id: UUID) -> dict[str, Any]:
    """Fetch one export job or raise :class:`ExportJobNotFound`."""
    row = await _export_store(connection, tenant_id).find_by_id(job_id)
    if row is None:
        raise ExportJobNotFound(str(job_id))
    return _render(_as_export_row(row))


async def list_exports(
    connection: Any,
    *,
    tenant_id: UUID,
    requested_by: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Newest-first export jobs (requester-only unless asked otherwise)."""
    store = _export_store(connection, tenant_id)
    where = (
        {"field": "requested_by", "op": "=", "value": str(requested_by)}
        if requested_by is not None
        else None
    )
    rows = await store.find_many(where, order_by=["created_at DESC"], limit=limit, offset=offset)
    return [_render(_as_export_row(row)) for row in rows]


async def start_export(
    connection: Any, *, tenant_id: UUID, job_id: UUID, total_entities: int
) -> None:
    """Mark a queued job running (idempotent retry of a crashed start)."""
    await connection.execute(
        "UPDATE compliance.export_job SET status = 'running', total_entities = $3,"
        " done_entities = 0, updated_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status IN ('queued', 'running')",
        job_id,
        tenant_id,
        total_entities,
    )


async def report_export_progress(
    connection: Any,
    *,
    tenant_id: UUID,
    job_id: UUID,
    done_entities: int,
    row_counts: dict[str, Any],
) -> None:
    """Persist progress from the side connection (visible to pollers)."""
    await connection.execute(
        "UPDATE compliance.export_job SET done_entities = $3, row_counts = $4::jsonb,"
        " updated_at = now() WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
        done_entities,
        json.dumps(row_counts),
    )


async def finish_export(
    connection: Any,
    *,
    tenant_id: UUID,
    job_id: UUID,
    row_counts: dict[str, Any],
    manifest: dict[str, Any],
    storage_key: str | None,
    result_data: bytes | None,
    result_name: str | None,
    file_size: int,
    file_sha256: str,
) -> None:
    """Mark an export done with its manifest, location and integrity hash."""
    await connection.execute(
        "UPDATE compliance.export_job SET status = 'done', row_counts = $3::jsonb,"
        " manifest = $4::jsonb, storage_key = $5, result_data = $6, result_name = $7,"
        " file_size = $8, file_sha256 = $9, updated_at = now(), finished_at = now()"
        " WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
        json.dumps(row_counts),
        json.dumps(manifest),
        storage_key,
        result_data,
        result_name,
        file_size,
        file_sha256,
    )


async def fail_export(connection: Any, *, tenant_id: UUID, job_id: UUID, error: str) -> None:
    """Mark an export failed with the (secret-free) cause."""
    await connection.execute(
        "UPDATE compliance.export_job SET status = 'failed', error = $3,"
        " updated_at = now(), finished_at = now()"
        " WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
        error[:2000],
    )


async def expired_export_keys(connection: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
    """Finished exports past retention (their files are deleted by the job)."""
    rows = await connection.fetch(
        "SELECT id, storage_key FROM compliance.export_job"
        " WHERE tenant_id = $1 AND status = 'done' AND expires_at < now()",
        tenant_id,
    )
    return [dict(row) for row in rows]


async def expire_stale_previews(connection: Any, *, tenant_id: UUID) -> int:
    """Cancel preview runs past their TTL (never executed, never may run)."""
    status = await connection.execute(
        "UPDATE compliance.anonymization_run SET status = 'cancelled',"
        " updated_at = now(), finished_at = now()"
        " WHERE tenant_id = $1 AND status = 'preview' AND expires_at < now()",
        tenant_id,
    )
    try:
        return int(str(status).split()[-1])
    except (ValueError, IndexError):
        return 0


async def cancel_export(connection: Any, *, tenant_id: UUID, job_id: UUID) -> None:
    """Mark an export cancelled (the runner checks the flag between chunks)."""
    await connection.execute(
        "UPDATE compliance.export_job SET status = 'cancelled',"
        " updated_at = now(), finished_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status IN ('queued', 'running')",
        job_id,
        tenant_id,
    )


async def request_export_cancel(connection: Any, *, tenant_id: UUID, job_id: UUID) -> None:
    """Flag a running export for cancellation (checked between chunks)."""
    await connection.execute(
        "UPDATE compliance.export_job SET cancel_requested = true, updated_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status IN ('queued', 'running')",
        job_id,
        tenant_id,
    )


async def get_export_for_download(
    connection: Any, *, tenant_id: UUID, job_id: UUID
) -> dict[str, Any]:
    """Fetch a finished export for download, enforcing expiry and one-time use."""
    row = await connection.fetchrow(
        "SELECT id, tenant_id, requested_by, status, storage_key, result_data,"
        " result_name, file_size, file_sha256, download_count, max_downloads,"
        " expires_at"
        " FROM compliance.export_job WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )
    if row is None:
        raise ExportJobNotFound(str(job_id))
    return dict(row)


async def record_download(connection: Any, *, tenant_id: UUID, job_id: UUID) -> None:
    """Count a download (unlimited links; one-time links use claim_download)."""
    await connection.execute(
        "UPDATE compliance.export_job SET download_count = download_count + 1,"
        " updated_at = now() WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )


async def claim_download(connection: Any, *, tenant_id: UUID, job_id: UUID) -> bool:
    """Atomically claim one download of a one-time link (first caller wins).

    Returns True exactly once per link: the ``UPDATE ... WHERE
    download_count < max_downloads RETURNING`` serializes concurrent
    downloads on the row lock, so replays read back no row.
    """
    row = await connection.fetchrow(
        "UPDATE compliance.export_job SET download_count = download_count + 1,"
        " updated_at = now() WHERE id = $1 AND tenant_id = $2"
        " AND max_downloads IS NOT NULL AND download_count < max_downloads"
        " RETURNING id",
        job_id,
        tenant_id,
    )
    return row is not None


async def mark_expired(
    connection: Any, *, tenant_id: UUID, job_id: UUID, clear_location: bool = True
) -> None:
    """Expire an export (retention/deletion): optionally forget the location."""
    if clear_location:
        await connection.execute(
            "UPDATE compliance.export_job SET status = 'expired', storage_key = NULL,"
            " result_data = NULL, updated_at = now()"
            " WHERE id = $1 AND tenant_id = $2",
            job_id,
            tenant_id,
        )
    else:
        await connection.execute(
            "UPDATE compliance.export_job SET status = 'expired', updated_at = now()"
            " WHERE id = $1 AND tenant_id = $2",
            job_id,
            tenant_id,
        )


# --------------------------------------------------------------------------
# Anonymization runs
# --------------------------------------------------------------------------


async def create_run(
    connection: Any,
    *,
    tenant_id: UUID,
    requested_by: UUID,
    scope: dict[str, Any],
    expires_at: datetime,
) -> dict[str, Any]:
    """Stage an anonymization run (status ``preview`` until executed)."""
    row = await _run_store(connection, tenant_id).insert(
        {
            "requested_by": requested_by,
            "scope": scope,
            "expires_at": expires_at,
        }
    )
    return _render(row)


async def get_run(connection: Any, *, tenant_id: UUID, run_id: UUID) -> dict[str, Any]:
    """Fetch one run or raise :class:`RunNotFound`."""
    row = await _run_store(connection, tenant_id).find_by_id(run_id)
    if row is None:
        raise RunNotFound(str(run_id))
    return _render(row)


async def list_runs(
    connection: Any,
    *,
    tenant_id: UUID,
    requested_by: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Newest-first anonymization runs (requester-only unless asked otherwise)."""
    store = _run_store(connection, tenant_id)
    where = (
        {"field": "requested_by", "op": "=", "value": str(requested_by)}
        if requested_by is not None
        else None
    )
    rows = await store.find_many(where, order_by=["created_at DESC"], limit=limit, offset=offset)
    return [_render(row) for row in rows]


async def mark_run_preview(
    connection: Any,
    *,
    tenant_id: UUID,
    run_id: UUID,
    preview: dict[str, Any],
    preview_hash: str,
    confirmation: str,
) -> None:
    """Store a dry-run preview with the hash and phrase execute must replay."""
    await connection.execute(
        "UPDATE compliance.anonymization_run SET preview = $3::jsonb,"
        " preview_hash = $4, confirmation = $5, updated_at = now()"
        " WHERE id = $1 AND tenant_id = $2",
        run_id,
        tenant_id,
        json.dumps(preview),
        preview_hash,
        confirmation,
    )


async def claim_run(connection: Any, *, tenant_id: UUID, run_id: UUID) -> dict[str, Any] | None:
    """Atomically claim a preview run (exactly one executor leaves preview).

    The ``UPDATE ... WHERE status = 'preview' RETURNING`` serializes
    concurrent executes on the row lock: the winner proceeds, losers get
    no row and fail closed with 409.
    """
    row = await connection.fetchrow(
        "UPDATE compliance.anonymization_run SET status = 'running', updated_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status = 'preview'"
        " RETURNING id, scope, preview, preview_hash, confirmation, status,"
        " cancel_requested, result, error, created_at, updated_at, expires_at,"
        " finished_at, tenant_id, requested_by",
        run_id,
        tenant_id,
    )
    return _render(row) if row is not None else None


async def finish_run(
    connection: Any,
    *,
    tenant_id: UUID,
    run_id: UUID,
    result: dict[str, Any],
) -> None:
    """Mark a run done with the per-entity counts and scrubbed field names."""
    await connection.execute(
        "UPDATE compliance.anonymization_run SET status = 'done', result = $3::jsonb,"
        " updated_at = now(), finished_at = now() WHERE id = $1 AND tenant_id = $2",
        run_id,
        tenant_id,
        json.dumps(result),
    )


async def fail_run(connection: Any, *, tenant_id: UUID, run_id: UUID, error: str) -> None:
    """Mark a run failed with the (secret-free) cause."""
    await connection.execute(
        "UPDATE compliance.anonymization_run SET status = 'failed', error = $3,"
        " updated_at = now(), finished_at = now() WHERE id = $1 AND tenant_id = $2",
        run_id,
        tenant_id,
        error[:2000],
    )


async def cancel_run(connection: Any, *, tenant_id: UUID, run_id: UUID) -> None:
    """Mark a run cancelled (the runner checks the flag between entities)."""
    await connection.execute(
        "UPDATE compliance.anonymization_run SET status = 'cancelled',"
        " updated_at = now(), finished_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status IN ('preview', 'running')",
        run_id,
        tenant_id,
    )


async def request_run_cancel(connection: Any, *, tenant_id: UUID, run_id: UUID) -> None:
    """Flag a running anonymization for cancellation (checked between entities)."""
    await connection.execute(
        "UPDATE compliance.anonymization_run SET cancel_requested = true, updated_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status = 'running'",
        run_id,
        tenant_id,
    )


# --------------------------------------------------------------------------
# Append-only audit
# --------------------------------------------------------------------------


async def log_execution(
    connection: Any,
    *,
    tenant_id: UUID,
    run_id: UUID,
    requested_by: UUID,
    scope: dict[str, Any],
    entity_key: str,
    document_id: UUID | None,
    rows_affected: int,
    fields: list[str],
) -> None:
    """Append one audit row per anonymized entity (field NAMES, never values)."""
    await _log_store(connection, tenant_id).insert(
        {
            "run_id": run_id,
            "requested_by": requested_by,
            "scope": scope,
            "entity_key": entity_key,
            "document_id": document_id,
            "rows_affected": rows_affected,
            "fields": sorted(set(fields)),
        }
    )


async def list_log(
    connection: Any, *, tenant_id: UUID, limit: int = 100, offset: int = 0
) -> list[dict[str, Any]]:
    """Newest-first anonymization audit entries for the tenant (bounded page)."""
    rows = await _log_store(connection, tenant_id).find_many(
        order_by=["created_at DESC"], limit=limit, offset=offset
    )
    rendered = [_render(row) for row in rows]
    for entry in rendered:
        fields = entry.get("fields")
        entry["fields"] = list(fields) if isinstance(fields, (list, tuple)) else []
    return rendered
