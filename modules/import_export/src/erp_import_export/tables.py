"""``import_export.transfer_job`` row access (issues #52, #223).

Every helper takes the request's tenant-scoped engine connection and the
tenant id, and filters by ``tenant_id`` exactly as for business tables: a
job id from another tenant reads as missing (404), never as forbidden.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from erp_core.sdk import NOW, Lt, Ne, Table, insert, update, update_where

from erp_import_export import limits

TRANSFER_JOB = Table(
    "import_export.transfer_job",
    columns=(
        "kind",
        "entity_key",
        "status",
        "requested_by",
        "params",
        "file_name",
        "content_type",
        "file_data",
        "result_name",
        "result_type",
        "result_data",
        "shown",
        "total_rows",
        "done_rows",
        "failed_rows",
        "summary",
        "expires_at",
        "created_at",
        "updated_at",
    ),
)

#: Columns ``update_job`` may set (the rest are fixed at creation).
_UPDATABLE = frozenset(
    {
        "status",
        "params",
        "result_name",
        "result_type",
        "result_data",
        "shown",
        "total_rows",
        "done_rows",
        "failed_rows",
        "summary",
        "expires_at",
    }
)

_JOB_COLUMNS = (
    "id, tenant_id, kind, entity_key, status, requested_by, params,"
    " file_name, content_type,"
    " octet_length(file_data) AS file_bytes,"
    " result_name, result_type,"
    " octet_length(result_data) AS result_bytes,"
    " total_rows, done_rows, failed_rows, summary, expires_at,"
    " created_at, updated_at"
)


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


def _job_view(row: dict[str, Any]) -> dict[str, Any]:
    """A stored row in the ``_JOB_COLUMNS`` shape: byte sizes, never the bytes."""
    view = {
        key: value for key, value in row.items() if key not in ("file_data", "result_data", "shown")
    }
    for column, size in (("file_data", "file_bytes"), ("result_data", "result_bytes")):
        data = row.get(column)
        view[size] = len(data) if data is not None else None
    return view


def _serialize_job(row: Any) -> dict[str, Any]:
    """Render a job row for API responses (no file bytes leave the row)."""
    mapping = dict(row)
    for key in ("id", "tenant_id", "requested_by"):
        value = mapping.get(key)
        mapping[key] = str(value) if isinstance(value, UUID) else value
    for key in ("expires_at", "created_at", "updated_at"):
        value = mapping.get(key)
        mapping[key] = value.isoformat() if isinstance(value, datetime) else value
    params = _json_object(mapping.get("params"))
    mapping["params"] = params
    summary = _json_object(mapping.get("summary"))
    mapping["summary"] = summary
    return mapping


async def create_job(
    connection: Any,
    *,
    tenant_id: UUID,
    kind: str,
    entity_key: str,
    requested_by: UUID,
    params: dict[str, Any],
    file_name: str | None = None,
    content_type: str | None = None,
    file_data: bytes | None = None,
    total_rows: int = 0,
) -> dict[str, Any]:
    """Insert a transfer job row; return the rendered job."""
    row = await insert(
        connection,
        TRANSFER_JOB,
        {
            "kind": kind,
            "entity_key": entity_key,
            "requested_by": requested_by,
            "params": json.dumps(params),
            "file_name": file_name,
            "content_type": content_type,
            "file_data": file_data,
            "total_rows": total_rows,
            "expires_at": limits.result_expiry(),
            "created_at": NOW,
            "updated_at": NOW,
        },
        tenant_id=tenant_id,
    )
    return _serialize_job(_job_view(row))


async def get_job(connection: Any, *, tenant_id: UUID, job_id: UUID) -> dict[str, Any] | None:
    """Fetch one job of this tenant; ``None`` reads as 404 (also cross-tenant)."""
    row = await connection.fetchrow(
        f"SELECT {_JOB_COLUMNS} FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )
    return _serialize_job(row) if row is not None else None


async def lock_job(connection: Any, *, tenant_id: UUID, job_id: UUID) -> bool:
    """Keep the job for this transaction; ``False`` while another one has it."""
    found = await connection.fetchval(
        "SELECT 1 FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2"
        " FOR NO KEY UPDATE SKIP LOCKED",
        job_id,
        tenant_id,
    )
    return found is not None


async def recent_exports(
    connection: Any,
    *,
    tenant_id: UUID,
    requested_by: UUID,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[Any]:
    """One person's exports, the newest first; ``format`` is empty once it expired."""
    rows: list[Any] = await connection.fetch(
        "SELECT id, entity_key, status, created_at, expires_at, params->>'format' AS format,"
        " coalesce((summary->>'truncated')::boolean, false) AS truncated"
        " FROM import_export.transfer_job"
        " WHERE tenant_id = $1 AND requested_by = $2 AND kind = 'export'"
        " AND ($3::timestamptz IS NULL OR (created_at, id) < ($3, $4::uuid))"
        " ORDER BY created_at DESC, id DESC LIMIT $5",
        tenant_id,
        requested_by,
        *(before or (None, None)),
        limit,
    )
    return rows


async def get_job_file(connection: Any, *, tenant_id: UUID, job_id: UUID) -> bytes | None:
    """Fetch the stored upload bytes for one job of this tenant."""
    raw: Any = await connection.fetchval(
        "SELECT file_data FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )
    return bytes(raw) if raw is not None else None


async def get_job_result(connection: Any, *, tenant_id: UUID, job_id: UUID) -> bytes | None:
    """Fetch the bytes of the finished file of one job of this tenant."""
    raw: Any = await connection.fetchval(
        "SELECT result_data FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )
    return bytes(raw) if raw is not None else None


async def get_shown(connection: Any, *, tenant_id: UUID, job_id: UUID) -> dict[str, Any]:
    """What the finished file of one job shows, as recorded with it."""
    return _json_object(
        await connection.fetchval(
            "SELECT shown FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2",
            job_id,
            tenant_id,
        )
    )


async def update_job(connection: Any, *, tenant_id: UUID, job_id: UUID, **fields: Any) -> None:
    """Update whitelisted job columns of one job of ``tenant_id``."""
    values: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in _UPDATABLE:
            raise ValueError(f"transfer_job: cannot update {key!r}")
        values[key] = json.dumps(value) if key in ("params", "shown", "summary") else value
    if not values:
        return
    await update(
        connection, TRANSFER_JOB, job_id, {**values, "updated_at": NOW}, tenant_id=tenant_id
    )


async def forget_jobs(connection: Any, *, tenant_id: UUID, overdue_only: bool) -> int:
    """Delete the files and the content of the tenant's jobs; return how many had any.

    The row stays, as ``expired``: who transferred how many records of which
    type, and when. ``overdue_only`` leaves the jobs that haven't expired.
    """
    where: dict[str, Any] = {"status": Ne("expired")}
    if overdue_only:
        where["expires_at"] = Lt(NOW)
    forgotten = await update_where(
        connection,
        TRANSFER_JOB,
        {
            "status": "expired",
            "params": "{}",
            "file_name": None,
            "file_data": None,
            "result_name": None,
            "result_data": None,
            "shown": "{}",
            "summary": "{}",
            "expires_at": NOW,
            "updated_at": NOW,
        },
        where,
        tenant_id=tenant_id,
    )
    return len(forgotten)
