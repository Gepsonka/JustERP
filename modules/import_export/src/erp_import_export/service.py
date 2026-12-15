"""Preview, import-run and export orchestration for transfers (issues #52, #223).

Everything flows through the single write path: the import run calls
:func:`create_document` / :func:`patch_document` per row, so hooks,
validation, naming, permissions, record rules and audit run exactly as
for an API call. The preview dry-run replays the pre-insert half of
that lifecycle (field validation, link checks, ``before_validate`` and
``validate`` hooks) without writing — naming allocation lives outside
the request transaction, so a real insert here would burn document
names. Exports page through :func:`list_documents`, so record rules,
field permission levels and hidden fields apply exactly like the list.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from erp_api.models import get_write_spec
from erp_api.resource.compiled import EngineHandle, _bundle_for, _field_levels
from erp_api.resource.errors import validate_write_values
from erp_api.resource.links import _validate_link_values
from erp_api.resource.read import list_documents
from erp_api.resource.write import (
    RequestHookContext,
    create_document,
    patch_document,
    reject_singleton_resource,
)
from erp_core import errors
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import can

from erp_import_export import limits, parse, tables
from erp_import_export.mapping import build_values, suggest_mapping
from erp_import_export.parse import ParsedFile, render_csv, render_xlsx

#: Role that may download another user's finished job files.
_TENANT_ADMIN_ROLE = "Tenant Admin"

#: Export page size: the list endpoint caps at its own max.
_EXPORT_PAGE_SIZE = 200


# ---------------------------------------------------------------------------
# Field inventory
# ---------------------------------------------------------------------------
async def _importable_fields(engine: EngineHandle, entity_key: str) -> list[dict[str, Any]]:
    """Writable, non-table fields the caller may map columns to.

    Computed, read-only and non-writable (field permission level) fields
    are never importable; ``table`` children ride with the parent API, not
    with a flat spreadsheet row. Singleton entities reject transfers.
    """
    await reject_singleton_resource(engine, entity_key)
    compiled, etag = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    grants = await _bundle_for(engine, entity_key)
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    writable = {
        name
        for name, _ in _field_levels(compiled)
        if name
        in {
            field.name
            for field in compiled.fields
            if not field.read_only and field.type not in ("computed", "table")
        }
    }
    from erp_core.permissions import writable_fields

    allowed = set(
        writable_fields(
            grants, roles=engine.roles, entity_key=entity_key, fields=_field_levels(compiled)
        )
    )
    return [
        {
            "name": field.name,
            "label": field.label,
            "type": field.type,
            "required": field.required or field.name in spec.required,
            "options": field.options,
        }
        for field in compiled.fields
        if field.name in writable and field.name in allowed
    ]


# ---------------------------------------------------------------------------
# Preview (upload → parse → suggest → dry-run validate)
# ---------------------------------------------------------------------------
async def preview_import(
    engine: EngineHandle, entity_key: str, file_name: str, data: bytes
) -> dict[str, Any]:
    """Store the upload and return the preview: columns, suggested mapping,
    type-converted sample rows, and dry-run validation of the first rows.
    """
    if len(data) > limits.MAX_UPLOAD_BYTES:
        raise errors.ValidationError(
            f"Invalid file: {len(data)} bytes, at most {limits.MAX_UPLOAD_BYTES}",
            field_errors=[{"field": "file", "message": "file is too large"}],
        )
    parsed = parse.parse_file(file_name, data)
    fields = await _importable_fields(engine, entity_key)
    suggested = suggest_mapping(parsed.columns, fields)
    fields_by_name = {field["name"]: field for field in fields}
    sample: list[dict[str, Any]] = []
    for lineno, cells in parsed.rows[: limits.PREVIEW_ROWS]:
        values, cell_errors = build_values(
            {column: suggested[column] for column in parsed.columns},
            parsed.columns,
            cells,
            fields_by_name,
        )
        sample.append({"row": lineno, "values": _jsonable(values), "errors": cell_errors})
    validation = await _dry_run(engine, entity_key, parsed, suggested, fields_by_name)
    job = await tables.create_job(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        kind="import",
        entity_key=entity_key,
        requested_by=engine.user_id,
        params={"columns": parsed.columns, "suggested_mapping": suggested},
        file_name=file_name,
        content_type=(
            "text/csv"
            if parsed.format == "csv"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        file_data=data,
        total_rows=len(parsed.rows),
    )
    return {
        "job": job,
        "columns": parsed.columns,
        "suggested_mapping": suggested,
        "fields": fields,
        "rows": sample,
        "validation": validation,
    }


async def _dry_run(
    engine: EngineHandle,
    entity_key: str,
    parsed: ParsedFile,
    suggested: dict[str, str | None],
    fields_by_name: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Validate the first rows without writing (naming is never allocated)."""
    mapping_confirmed = {column: suggested[column] for column in parsed.columns}
    valid = 0
    invalid = 0
    row_errors: list[dict[str, Any]] = []
    for lineno, cells in parsed.rows[: limits.DRY_RUN_ROWS]:
        values, cell_errors = build_values(mapping_confirmed, parsed.columns, cells, fields_by_name)
        hook_errors = (
            await _validate_row_preview(engine, entity_key, values) if not cell_errors else []
        )
        problems = [*cell_errors, *hook_errors]
        if problems:
            invalid += 1
            row_errors.append({"row": lineno, "errors": problems})
        else:
            valid += 1
    return {
        "rows_checked": min(len(parsed.rows), limits.DRY_RUN_ROWS),
        "valid": valid,
        "invalid": invalid,
        "row_errors": row_errors,
    }


async def _validate_row_preview(
    engine: EngineHandle, entity_key: str, values: dict[str, Any]
) -> list[dict[str, str]]:
    """Replay the pre-insert half of the create lifecycle, without writes."""
    # The create gate runs before the try: PermissionDenied is a DomainError,
    # so raising it inside would collapse a 403 into a per-row problem.
    grants = await _bundle_for(engine, entity_key)
    if not can(
        grants,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=entity_key,
        right="create",
        for_create=True,
    ):
        raise errors.PermissionDenied(f"Import into {entity_key} is not allowed")
    try:
        compiled, etag = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
        spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
        validated = validate_write_values(entity_key, spec, dict(values))
        await _validate_link_values(
            engine, entity_key=entity_key, compiled=compiled, spec=spec, values=validated
        )
        doc: dict[str, Any] = {"docstatus": 0, **validated}
        ctx = RequestHookContext(tenant_id=engine.tenant_id, user_id=engine.user_id, engine=engine)
        await engine.registries.hooks.dispatch(
            entity_key, "before_validate", doc, ctx, controller=None
        )
        await engine.registries.hooks.dispatch(entity_key, "validate", doc, ctx, controller=None)
    except errors.ValidationError as exc:
        problems = list(exc.field_errors) or [{"field": "", "message": str(exc)}]
        return [{"field": item.get("field", ""), "message": item["message"]} for item in problems]
    except errors.DomainError as exc:
        return [{"field": "", "message": str(exc)}]
    return []


# ---------------------------------------------------------------------------
# Import run (the second call: confirmed mapping + options)
# ---------------------------------------------------------------------------
async def run_import(
    engine: EngineHandle,
    job_id: UUID,
    *,
    column_mapping: dict[str, str | None],
    mode: str = "create",
    key_field: str | None = None,
    on_missing: str = "error",
    on_error: str = "collect",
    atomic: bool = False,
) -> dict[str, Any]:
    """Run the confirmed import row by row through the write path."""
    if mode not in ("create", "update"):
        raise errors.ValidationError(
            f"Invalid mode {mode!r}: expected 'create' or 'update'",
            field_errors=[{"field": "mode", "message": "expected 'create' or 'update'"}],
        )
    if on_missing not in ("error", "create"):
        raise errors.ValidationError(
            f"Invalid on_missing {on_missing!r}: expected 'error' or 'create'",
            field_errors=[{"field": "on_missing", "message": "expected 'error' or 'create'"}],
        )
    if on_error not in ("collect", "fail"):
        raise errors.ValidationError(
            f"Invalid on_error {on_error!r}: expected 'collect' or 'fail'",
            field_errors=[{"field": "on_error", "message": "expected 'collect' or 'fail'"}],
        )
    job = await tables.get_job(engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id)
    if job is None or job["kind"] != "import":
        raise errors.NotFound(f"Unknown import {job_id}")
    # "running" is retryable: runs are synchronous, so it can only be left
    # behind by a previous attempt that raised (which rolled its own writes
    # back, including its status update).
    if job["status"] not in ("preview", "failed", "running"):
        raise errors.ValidationError(
            f"Import {job_id} already ran (status {job['status']})",
            field_errors=[{"field": "job", "message": "this import already ran"}],
        )
    entity_key = str(job["entity_key"])
    raw = await tables.get_job_file(engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id)
    if raw is None:
        raise errors.ValidationError(
            f"Import {job_id} has no stored file",
            field_errors=[{"field": "job", "message": "the uploaded file expired"}],
        )
    file_name = str(job.get("file_name") or "upload.csv")
    parsed = parse.parse_file(file_name, bytes(raw))
    fields = await _importable_fields(engine, entity_key)
    fields_by_name = {field["name"]: field for field in fields}
    unknown_targets = sorted(
        {
            target
            for target in column_mapping.values()
            if target is not None and target not in fields_by_name
        }
    )
    if unknown_targets:
        raise errors.ValidationError(
            f"Invalid mapping: unknown or non-writable field(s) {', '.join(unknown_targets)}",
            field_errors=[
                {"field": name, "message": "unknown or non-writable field"}
                for name in unknown_targets
            ],
        )
    if mode == "update" and not key_field:
        raise errors.ValidationError(
            "Update imports need a key field (for example 'name')",
            field_errors=[{"field": "key_field", "message": "key_field is required"}],
        )
    if atomic and len(parsed.rows) > limits.ATOMIC_MAX_ROWS:
        raise errors.ValidationError(
            f"Atomic import of {len(parsed.rows)} rows exceeds the cap of {limits.ATOMIC_MAX_ROWS}",
            field_errors=[{"field": "atomic", "message": "too many rows for an atomic import"}],
        )
    # Upfront gate (same hoisting rule as the preview): without any write
    # right at all the run is a 403, not per-row failures.
    grants = await _bundle_for(engine, entity_key)
    needed = "create" if mode == "create" else "write"
    if not can(
        grants,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=entity_key,
        right=needed,
        for_create=mode == "create",
    ):
        raise errors.PermissionDenied(f"Import into {entity_key} is not allowed")
    if atomic:
        on_error = "fail"
    await tables.update_job(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        job_id=job_id,
        status="running",
        total_rows=len(parsed.rows),
        done_rows=0,
        failed_rows=0,
    )
    created = 0
    updated = 0
    failed = 0
    failures: list[dict[str, Any]] = []
    key_cache: dict[str, tuple[UUID, int]] = {}
    connection = engine.tx.connection
    try:
        for lineno, cells in parsed.rows:
            values, cell_errors = build_values(
                column_mapping, parsed.columns, cells, fields_by_name
            )
            problems = list(cell_errors)
            if not problems:
                try:
                    if atomic:
                        outcome = await _apply_row(
                            engine,
                            entity_key,
                            values,
                            mode=mode,
                            key_field=key_field,
                            on_missing=on_missing,
                            key_cache=key_cache,
                        )
                    else:
                        async with connection.transaction():
                            outcome = await _apply_row(
                                engine,
                                entity_key,
                                values,
                                mode=mode,
                                key_field=key_field,
                                on_missing=on_missing,
                                key_cache=key_cache,
                            )
                except errors.DomainError as exc:
                    problems = _domain_problems(entity_key, exc)
                    outcome = None
            else:
                outcome = None
            if problems:
                failed += 1
                failures.append(
                    {
                        "row": lineno,
                        "values": parsed.raw_by_row.get(lineno, {}),
                        "errors": problems,
                    }
                )
                if on_error == "fail":
                    raise _ImportFailed(f"Import stopped at row {lineno}: {problems[0]['message']}")
            elif outcome == "updated":
                updated += 1
            else:
                created += 1
    except _ImportFailed as exc:
        # Raising rolls the request transaction back: no row from this run
        # persists (atomic and on_error=fail both abort the whole import),
        # the job row reverts to its pre-run status so the run stays
        # retryable, and the 400 below carries the row-level detail.
        raise errors.ValidationError(
            f"Import {job_id} stopped: {exc}",
            field_errors=[
                {
                    "field": f"row_{item['row']}",
                    "message": "; ".join(problem["message"] for problem in item["errors"]),
                }
                for item in failures
            ],
        ) from exc
    error_report: bytes | None = None
    if failures:
        header = ["row", *parsed.columns, "field", "message"]
        rows = [
            [str(item["row"])]
            + [item["values"].get(column, "") for column in parsed.columns]
            + [
                "; ".join(problem["field"] for problem in item["errors"]),
                "; ".join(problem["message"] for problem in item["errors"]),
            ]
            for item in failures[: limits.ERROR_REPORT_MAX_ROWS]
        ]
        error_report = render_csv(header, rows)
        if len(error_report) > limits.MAX_RESULT_BYTES:
            error_report = render_csv(
                header,
                [
                    [str(item["row"]), "(truncated — see summary)", "", ""]
                    for item in failures[: limits.ERROR_REPORT_MAX_ROWS]
                ],
            )
    summary: dict[str, Any] = {
        "created": created,
        "updated": updated,
        "failed": failed,
        "total": len(parsed.rows),
        "truncated_report": len(failures) > limits.ERROR_REPORT_MAX_ROWS,
    }
    await tables.update_job(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        job_id=job_id,
        status="done",
        result_name="errors.csv" if error_report else None,
        result_type="text/csv" if error_report else None,
        result_data=error_report,
        total_rows=len(parsed.rows),
        done_rows=created + updated,
        failed_rows=failed,
        summary=summary,
        expires_at=_expiry(),
    )
    return {
        "job_id": str(job_id),
        "status": "done",
        "summary": summary,
        "has_error_report": error_report is not None,
    }


class _ImportFailed(Exception):
    """Internal stop signal for ``on_error=fail`` (and atomic) imports."""


def _domain_problems(entity_key: str, exc: errors.DomainError) -> list[dict[str, str]]:
    if isinstance(exc, errors.ValidationError) and exc.field_errors:
        return [
            {"field": item.get("field", ""), "message": item["message"]}
            for item in exc.field_errors
        ]
    return [{"field": "", "message": str(exc)}]


async def _apply_row(
    engine: EngineHandle,
    entity_key: str,
    values: dict[str, Any],
    *,
    mode: str,
    key_field: str | None,
    on_missing: str,
    key_cache: dict[str, tuple[UUID, int]],
) -> str:
    """Create or update one row; return ``"created"`` or ``"updated"``."""
    if mode == "create" or key_field is None:
        await create_document(engine, entity_key, dict(values))
        return "created"
    key_value = values.get(key_field)
    if key_value is None:
        raise errors.ValidationError(
            f"Update needs {key_field!r} on every row",
            field_errors=[{"field": key_field, "message": "this field is required"}],
        )
    cache_key = f"{key_field}={key_value}"
    cached = key_cache.get(cache_key)
    if cached is None:
        found = await _find_by_key(engine, entity_key, key_field, key_value)
        if found is None:
            if on_missing == "create":
                await create_document(engine, entity_key, dict(values))
                return "created"
            raise errors.NotFound(f"Unknown {entity_key} with {key_field} {key_value!r}")
        cached = (found["id"], int(found["version"]))
        key_cache[cache_key] = cached
    document_id, version = cached
    body = {key: value for key, value in values.items() if key != key_field}
    body["version"] = version
    stored = await patch_document(engine, entity_key, document_id, body)
    key_cache[cache_key] = (document_id, int(stored["version"]))
    return "updated"


async def _find_by_key(
    engine: EngineHandle, entity_key: str, key_field: str, key_value: Any
) -> dict[str, Any] | None:
    """Find one document by an exact key value through the read path."""
    result = await list_documents(
        engine,
        entity_key,
        filters=json.dumps({"field": key_field, "op": "=", "value": _jsonable_key(key_value)}),
        fields="id,version",
        order_by=None,
        limit=2,
        cursor=None,
    )
    items = result["items"]
    return dict(items[0]) if len(items) == 1 else None


# ---------------------------------------------------------------------------
# Export (list-path paging → sanitized file on the job row)
# ---------------------------------------------------------------------------
async def start_export(
    engine: EngineHandle,
    entity_key: str,
    *,
    columns: list[str] | None,
    filters: str | None,
    order_by: str | None,
    file_format: str = "csv",
    limit: int = limits.EXPORT_DEFAULT_ROWS,
) -> dict[str, Any]:
    """Page through the list endpoint and store the sanitized result file."""
    if file_format not in ("csv", "xlsx"):
        raise errors.ValidationError(
            f"Invalid format {file_format!r}: expected 'csv' or 'xlsx'",
            field_errors=[{"field": "format", "message": "expected 'csv' or 'xlsx'"}],
        )
    if not 1 <= limit <= limits.EXPORT_MAX_ROWS:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {limits.EXPORT_MAX_ROWS}",
            field_errors=[{"field": "limit", "message": "limit out of range"}],
        )
    await reject_singleton_resource(engine, entity_key)
    job = await tables.create_job(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        kind="export",
        entity_key=entity_key,
        requested_by=engine.user_id,
        params={
            "columns": columns,
            "filters": filters,
            "order_by": order_by,
            "format": file_format,
            "limit": limit,
        },
    )
    await tables.update_job(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        job_id=UUID(str(job["id"])),
        status="running",
    )
    header: list[str] = list(columns or [])
    rows: list[list[str]] = []
    cursor: str | None = None
    truncated = False
    total = 0
    try:
        while True:
            page = await list_documents(
                engine,
                entity_key,
                filters=filters,
                fields=",".join(columns) if columns else None,
                order_by=order_by,
                limit=_EXPORT_PAGE_SIZE,
                cursor=cursor,
            )
            items = page["items"]
            if not header and items:
                header = [key for key in items[0] if key != "__sort"]
            for item in items:
                if total >= limit:
                    truncated = True
                    break
                rows.append([_export_cell(item.get(column)) for column in header])
                total += 1
            cursor = page["next_cursor"]
            if cursor is None or total >= limit:
                break
        payload = render_csv(header, rows) if file_format == "csv" else render_xlsx(header, rows)
        if len(payload) > limits.MAX_RESULT_BYTES:
            raise errors.ValidationError(
                "Export is too large: narrow the filters or columns",
                field_errors=[{"field": "limit", "message": "export exceeds the file cap"}],
            )
    except Exception as exc:
        await tables.update_job(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            job_id=UUID(str(job["id"])),
            status="failed",
            done_rows=total,
            summary={"error": str(exc)},
        )
        raise
    result_name = f"{entity_key}-export.{file_format}"
    await tables.update_job(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        job_id=UUID(str(job["id"])),
        status="done",
        result_name=result_name,
        result_type="text/csv"
        if file_format == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        result_data=payload,
        total_rows=total,
        done_rows=total,
        summary={"rows": total, "format": file_format, "truncated": truncated},
        expires_at=_expiry(),
    )
    return {
        "job_id": str(job["id"]),
        "status": "done",
        "summary": {"rows": total, "format": file_format, "truncated": truncated},
    }


def _export_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, (UUID,)):
        return str(value)
    if isinstance(value, (dict, list)):
        import json as _json

        return _json.dumps(value, default=str)
    return str(value)


def _expiry() -> datetime:
    return datetime.now(UTC) + timedelta(days=limits.RESULT_TTL_DAYS)


# ---------------------------------------------------------------------------
# Owned downloads (error reports and exports)
# ---------------------------------------------------------------------------
async def download_result(
    engine: EngineHandle, job_id: UUID, *, kind: str
) -> tuple[str, str, bytes]:
    """Return ``(name, content_type, bytes)`` for a finished job the caller owns.

    Another tenant's id — or another user's id without the Tenant Admin
    role — reads as 404, never 403, so job ids are not enumerable.
    """
    job = await tables.get_job_result(
        engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id
    )
    if (
        job is None
        or job["status"] != "done"
        or job["result_data"] is None
        or (
            kind == "export" and str(job.get("result_name", "")).endswith(".csv") is False and False
        )
    ):
        raise errors.NotFound(f"Unknown download {job_id}")
    full = await tables.get_job(engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id)
    assert full is not None
    if full["kind"] != kind:
        raise errors.NotFound(f"Unknown download {job_id}")
    owner = UUID(str(full["requested_by"]))
    if owner != engine.user_id and _TENANT_ADMIN_ROLE not in engine.roles:
        raise errors.NotFound(f"Unknown download {job_id}")
    expires = full.get("expires_at")
    now = datetime.now(UTC)
    if isinstance(expires, str):
        expired = datetime.fromisoformat(expires) < now
    elif isinstance(expires, datetime):
        moment = expires if expires.tzinfo else expires.replace(tzinfo=UTC)
        expired = moment < now
    else:
        expired = False
    if expired:
        raise errors.NotFound(f"Unknown download {job_id}")
    raw = job["result_data"]
    return (
        str(job["result_name"] or "download"),
        str(job["result_type"] or "application/octet-stream"),
        bytes(raw),
    )


def _jsonable_key(value: Any) -> Any:
    """Render a coerced key value JSON-safe for the list filter DSL."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _jsonable(values: dict[str, Any]) -> dict[str, Any]:
    """Render coerced values preview-safe (Decimal/UUID/datetime → text)."""
    from decimal import Decimal

    out: dict[str, Any] = {}
    for key, value in values.items():
        if isinstance(value, (Decimal, UUID, datetime)):
            out[key] = str(value)
        elif isinstance(value, (date, time)):
            out[key] = value.isoformat()
        else:
            out[key] = value
    return out
