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
    row = await connection.fetchrow(
        "INSERT INTO import_export.transfer_job"
        " (tenant_id, kind, entity_key, requested_by, params,"
        "  file_name, content_type, file_data, total_rows)"
        " VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8, $9)"
        f" RETURNING {_JOB_COLUMNS}",
        tenant_id,
        kind,
        entity_key,
        requested_by,
        json.dumps(params),
        file_name,
        content_type,
        file_data,
        total_rows,
    )
    return _serialize_job(row)


async def get_job(connection: Any, *, tenant_id: UUID, job_id: UUID) -> dict[str, Any] | None:
    """Fetch one job of this tenant; ``None`` reads as 404 (also cross-tenant)."""
    row = await connection.fetchrow(
        f"SELECT {_JOB_COLUMNS} FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )
    return _serialize_job(row) if row is not None else None


async def get_job_file(connection: Any, *, tenant_id: UUID, job_id: UUID) -> bytes | None:
    """Fetch the stored upload bytes for one job of this tenant."""
    raw: Any = await connection.fetchval(
        "SELECT file_data FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )
    return bytes(raw) if raw is not None else None


async def get_job_result(
    connection: Any, *, tenant_id: UUID, job_id: UUID
) -> dict[str, Any] | None:
    """Fetch the stored result file (name, type, bytes) for one job."""
    row = await connection.fetchrow(
        "SELECT result_name, result_type, result_data, status, expires_at"
        " FROM import_export.transfer_job WHERE id = $1 AND tenant_id = $2",
        job_id,
        tenant_id,
    )
    return dict(row) if row is not None else None


async def update_job(connection: Any, *, tenant_id: UUID, job_id: UUID, **fields: Any) -> None:
    """Update whitelisted job columns of one job of ``tenant_id``."""
    allowed = {
        "status",
        "params",
        "result_name",
        "result_type",
        "result_data",
        "total_rows",
        "done_rows",
        "failed_rows",
        "summary",
        "expires_at",
    }
    assignments: list[str] = []
    values: list[Any] = [tenant_id]
    for key, value in fields.items():
        if key not in allowed:
            raise ValueError(f"transfer_job: cannot update {key!r}")
        values.append(json.dumps(value) if key in ("params", "summary") else value)
        assignments.append(f"{key} = ${len(values)}")
    if not assignments:
        return
    values.append(job_id)
    await connection.execute(
        f"UPDATE import_export.transfer_job SET {', '.join(assignments)},"
        f" updated_at = now() WHERE tenant_id = $1 AND id = ${len(values)}",
        *values,
    )
