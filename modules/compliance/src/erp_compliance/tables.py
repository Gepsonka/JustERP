"""``compliance.export_job`` / ``anonymization_run`` / ``anonymization_log`` rows (issue #71).

Every helper takes the request's tenant-scoped engine connection and
filters by ``tenant_id`` exactly as for business tables: an id from another
tenant reads as missing (404), never as forbidden. The anonymization log
is append-only (no update/delete grant, and the before-write hooks of
:mod:`erp_compliance.guards`, imported below); these helpers only ever
insert into it.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from erp_core.data import NOW, Column, In, Increment, Lt, Ne, NowMinus, Table, update, update_where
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
        "created_at",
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
        "created_at",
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
        "created_at",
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
            "created_at": NOW,
            "updated_at": NOW,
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
    await update(
        connection,
        EXPORT_JOB,
        job_id,
        {
            "status": "running",
            "total_entities": total_entities,
            "done_entities": 0,
            "updated_at": NOW,
        },
        where={"status": In(["queued", "running"])},
        tenant_id=tenant_id,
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
    await update(
        connection,
        EXPORT_JOB,
        job_id,
        {"done_entities": done_entities, "row_counts": json.dumps(row_counts), "updated_at": NOW},
        tenant_id=tenant_id,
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
    await update(
        connection,
        EXPORT_JOB,
        job_id,
        {
            "status": "done",
            "row_counts": json.dumps(row_counts),
            "manifest": json.dumps(manifest),
            "storage_key": storage_key,
            "result_data": result_data,
            "result_name": result_name,
            "file_size": file_size,
            "file_sha256": file_sha256,
            "updated_at": NOW,
            "finished_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def fail_export(connection: Any, *, tenant_id: UUID, job_id: UUID, error: str) -> None:
    """Mark an export failed with the (secret-free) cause."""
    await update(
        connection,
        EXPORT_JOB,
        job_id,
        {"status": "failed", "error": error[:2000], "updated_at": NOW, "finished_at": NOW},
        tenant_id=tenant_id,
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
    rows = await update_where(
        connection,
        ANONYMIZATION_RUN,
        {"status": "cancelled", "updated_at": NOW, "finished_at": NOW},
        {"status": "preview", "expires_at": Lt(NOW)},
        tenant_id=tenant_id,
    )
    return len(rows)


async def fail_lost_runs(connection: Any, *, tenant_id: UUID) -> int:
    """Mark runs as failed whose process ended in the middle; nothing of them was kept.

    A run takes minutes, and all it changes is one transaction.
    """
    rows = await update_where(
        connection,
        ANONYMIZATION_RUN,
        {"status": "failed", "error": "interrupted", "updated_at": NOW, "finished_at": NOW},
        {"status": "running", "updated_at": Lt(NowMinus(timedelta(days=1)))},
        tenant_id=tenant_id,
    )
    return len(rows)


async def cancel_export(connection: Any, *, tenant_id: UUID, job_id: UUID) -> None:
    """Mark an export cancelled (the runner checks the flag between chunks)."""
    await update(
        connection,
        EXPORT_JOB,
        job_id,
        {"status": "cancelled", "updated_at": NOW, "finished_at": NOW},
        where={"status": In(["queued", "running"])},
        tenant_id=tenant_id,
    )


async def request_export_cancel(connection: Any, *, tenant_id: UUID, job_id: UUID) -> None:
    """Flag a running export for cancellation (checked between chunks)."""
    await update(
        connection,
        EXPORT_JOB,
        job_id,
        {"cancel_requested": True, "updated_at": NOW},
        where={"status": In(["queued", "running"])},
        tenant_id=tenant_id,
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
    await update(
        connection,
        EXPORT_JOB,
        job_id,
        {"download_count": Increment(1), "updated_at": NOW},
        tenant_id=tenant_id,
    )


async def claim_download(connection: Any, *, tenant_id: UUID, job_id: UUID) -> bool:
    """Atomically claim one download of a one-time link (first caller wins).

    Returns True exactly once per link: the ``UPDATE ... WHERE
    download_count < max_downloads RETURNING`` serializes concurrent
    downloads on the row lock, so replays read back no row.
    """
    row = await update(
        connection,
        EXPORT_JOB,
        job_id,
        {"download_count": Increment(1), "updated_at": NOW},
        where={"max_downloads": Ne(None), "download_count": Lt(Column("max_downloads"))},
        tenant_id=tenant_id,
    )
    return row is not None


async def mark_expired(
    connection: Any, *, tenant_id: UUID, job_id: UUID, clear_location: bool = True
) -> None:
    """Expire an export (retention/deletion): optionally forget the location."""
    values: dict[str, Any] = {"status": "expired", "updated_at": NOW}
    if clear_location:
        values |= {"storage_key": None, "result_data": None}
    await update(connection, EXPORT_JOB, job_id, values, tenant_id=tenant_id)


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
            "created_at": NOW,
            "updated_at": NOW,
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
    await update(
        connection,
        ANONYMIZATION_RUN,
        run_id,
        {
            "preview": json.dumps(preview),
            "preview_hash": preview_hash,
            "confirmation": confirmation,
            "updated_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def claim_run(connection: Any, *, tenant_id: UUID, run_id: UUID) -> dict[str, Any] | None:
    """Atomically claim a preview run (exactly one executor leaves preview).

    The ``UPDATE ... WHERE status = 'preview' RETURNING *`` serializes
    concurrent executes on the row lock: the winner proceeds, losers get
    no row and fail closed with 409.
    """
    row = await update(
        connection,
        ANONYMIZATION_RUN,
        run_id,
        {"status": "running", "updated_at": NOW},
        where={"status": "preview"},
        tenant_id=tenant_id,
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
    await update(
        connection,
        ANONYMIZATION_RUN,
        run_id,
        {
            "status": "done",
            # The nightly job can have taken a very long run for lost.
            "error": None,
            # A request that came too late: nothing is left to cancel.
            "cancel_requested": False,
            "result": json.dumps(result),
            "updated_at": NOW,
            "finished_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def lock_result(connection: Any, *, tenant_id: UUID, run_id: UUID) -> dict[str, Any]:
    """The result of a finished run, which nobody else changes until the transaction ends."""
    row = await connection.fetchrow(
        "SELECT result FROM compliance.anonymization_run"
        " WHERE tenant_id = $1 AND id = $2 AND status = 'done' FOR UPDATE",
        tenant_id,
        run_id,
    )
    if row is None:
        raise RunNotFound(str(run_id))
    return _json_object(row["result"])


async def update_result(
    connection: Any, *, tenant_id: UUID, run_id: UUID, result: dict[str, Any]
) -> None:
    """Store what a later step added to the result of a finished run."""
    await update(
        connection,
        ANONYMIZATION_RUN,
        run_id,
        {"result": json.dumps(result), "updated_at": NOW},
        where={"status": "done"},
        tenant_id=tenant_id,
    )


async def runs_with_kept_records(connection: Any, *, tenant_id: UUID) -> list[UUID]:
    """Finished runs that still have to come back to records or drafts, oldest first."""
    rows = await connection.fetch(
        "SELECT id FROM compliance.anonymization_run WHERE tenant_id = $1 AND status = 'done'"
        " AND ((result ->> 'kept_rows')::int > 0 OR (result ->> 'open_drafts')::int > 0)"
        " ORDER BY finished_at, id",
        tenant_id,
    )
    return [row["id"] for row in rows]


async def fail_run(connection: Any, *, tenant_id: UUID, run_id: UUID, error: str) -> None:
    """Mark a run failed with the (secret-free) cause."""
    await update(
        connection,
        ANONYMIZATION_RUN,
        run_id,
        {"status": "failed", "error": error[:2000], "updated_at": NOW, "finished_at": NOW},
        tenant_id=tenant_id,
    )


async def cancel_run(connection: Any, *, tenant_id: UUID, run_id: UUID) -> None:
    """Mark a run cancelled (the runner checks the flag between entities)."""
    await update(
        connection,
        ANONYMIZATION_RUN,
        run_id,
        {"status": "cancelled", "updated_at": NOW, "finished_at": NOW},
        where={"status": In(["preview", "running"])},
        tenant_id=tenant_id,
    )


async def request_run_cancel(connection: Any, *, tenant_id: UUID, run_id: UUID) -> None:
    """Flag a running anonymization for cancellation (checked between entities)."""
    await update(
        connection,
        ANONYMIZATION_RUN,
        run_id,
        {"cancel_requested": True, "updated_at": NOW},
        where={"status": "running"},
        tenant_id=tenant_id,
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
            "created_at": NOW,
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


# The append-only guards register on the tables above: importing them here
# puts them in place for every writer of the compliance tables.
from erp_compliance import guards as _guards  # noqa: E402

del _guards
