"""Preview, import-run and export orchestration for transfers (issues #52, #223).

Everything flows through the single write path: the import run calls
:func:`create_document` / :func:`patch_document` per row, so hooks,
validation, naming, permissions, record rules and audit run exactly as
for an API call. The preview dry-run replays the pre-insert half of
that lifecycle (field validation, link checks, ``before_validate`` and
``validate`` hooks) without writing — naming allocation lives outside
the request transaction, so a real insert here would burn document
names. Exports read the list itself, so record rules, field permission
levels and hidden fields apply exactly like on the screen.
Who may do any of it, and who sees a job, is decided in
:mod:`erp_import_export.access`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import (
    EngineHandle,
    create_document,
    list_documents,
    lock_new_documents,
    patch_document,
    validate_document,
)
from erp_core.sdk.files import hold_off_erasure, read_at_once, wait_for_files
from erp_core.sdk.language import explain
from erp_core.sdk.written import write_number
from erp_core.time_zones import iso_text, short_text

from erp_import_export import access, limits, parse, tables
from erp_import_export.cells import NUMBER_TYPES, as_written
from erp_import_export.mapping import Reader, build_values, suggest_mapping
from erp_import_export.parse import ParsedFile, render_csv, render_xlsx
from erp_import_export.reading import (
    cut_number,
    mapped_columns,
    reading_view,
    refuse_what_misleads,
    understand,
)

MODULE: Final = "import_export"


# ---------------------------------------------------------------------------
# Preview (upload → parse → suggest → dry-run validate)
# ---------------------------------------------------------------------------
async def preview_import(
    engine: EngineHandle,
    entity_key: str,
    file_name: str,
    data: bytes,
    *,
    reader: Reader,
) -> dict[str, Any]:
    """Store the upload and return the preview: columns, suggested mapping, how
    numbers and dates are read, type-converted sample rows, and dry-run
    validation of the first rows.
    ``reader`` is the caller: labels and messages are in their language.
    """
    await access.require_import(engine, entity_key)
    if len(data) > limits.MAX_UPLOAD_BYTES:
        raise errors.ValidationError(
            f"Invalid file: {len(data)} bytes, at most {limits.MAX_UPLOAD_BYTES}",
            field_errors=[{"field": "file", "message": "file is too large"}],
        )
    if "\x00" in file_name:
        raise errors.ValidationError(
            "Invalid file: its name has a character that cannot be stored",
            field_errors=[{"field": "file", "message": "file name cannot be stored"}],
        )
    parsed = parse.parse_file(file_name, data)
    fields = await _offered_fields(engine, entity_key, reader)
    await hold_off_erasure(engine.tx.connection, tenant_id=engine.tenant_id, module=MODULE)
    suggested = suggest_mapping(parsed.columns, fields)
    shown = await _shown(engine, entity_key, parsed, suggested, fields, reader=reader)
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
        **shown,
    }


async def preview_again(
    engine: EngineHandle,
    entity_key: str,
    job_id: UUID,
    *,
    reader: Reader,
    column_mapping: dict[str, str | None],
) -> dict[str, Any]:
    """How the stored upload is read with another mapping or another way of writing.

    A way that ``reader`` leaves open is suggested, as in the first preview.
    """
    await access.visible_job(engine, job_id, kind="import", entity_key=entity_key)
    await access.require_import(engine, entity_key)
    parsed = await _stored_upload(engine, job_id)
    fields = await _offered_fields(engine, entity_key, reader)
    _check_targets(column_mapping, fields)
    return await _shown(engine, entity_key, parsed, column_mapping, fields, reader=reader)


async def _offered_fields(
    engine: EngineHandle, entity_key: str, reader: Reader
) -> list[dict[str, Any]]:
    """The fields that a column can go into, with the reader's labels."""
    return [
        {
            **field,
            "source_label": field["label"],
            "label": reader.labels.get(field["name"], field["label"]),
        }
        for field in await access.importable_fields(engine, entity_key)
    ]


async def _shown(
    engine: EngineHandle,
    entity_key: str,
    parsed: ParsedFile,
    mapping: dict[str, str | None],
    fields: list[dict[str, Any]],
    *,
    reader: Reader,
) -> dict[str, Any]:
    """The part of a preview that depends on the mapping and on how the file is written."""
    fields_by_name = {field["name"]: field for field in fields}
    reading = understand(
        mapped_columns(parsed, mapping, fields_by_name),
        reader.writing,
        language=reader.language,
    )
    reader = replace(reader, writing=reading.writing, comma_separated=parsed.delimiter == ",")
    cut = cut_number(parsed, reading.columns)
    sample: list[dict[str, Any]] = []
    for lineno, cells in parsed.rows[: limits.PREVIEW_ROWS]:
        values, cell_errors = build_values(mapping, parsed.columns, cells, fields_by_name, reader)
        sample.append({"row": lineno, "values": _jsonable(values), "errors": cell_errors})
    return {
        "reading": {
            **reading_view(reading, reader=reader),
            "hint": cut
            and reader.say("import_export.reading.cut", row=str(cut[0]), one=cut[1], two=cut[2]),
        },
        "rows": sample,
        "validation": await _dry_run(
            engine, entity_key, parsed, mapping, fields_by_name, reader=reader
        ),
    }


async def _dry_run(
    engine: EngineHandle,
    entity_key: str,
    parsed: ParsedFile,
    mapping: dict[str, str | None],
    fields_by_name: dict[str, dict[str, Any]],
    *,
    reader: Reader,
) -> dict[str, Any]:
    """Validate the first rows without writing (naming is never allocated)."""
    valid = 0
    invalid = 0
    row_errors: list[dict[str, Any]] = []
    for lineno, cells in parsed.rows[: limits.DRY_RUN_ROWS]:
        values, cell_errors = build_values(mapping, parsed.columns, cells, fields_by_name, reader)
        hook_errors = (
            await _validate_row_preview(engine, entity_key, values, reader)
            if not cell_errors
            else []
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
    engine: EngineHandle, entity_key: str, values: dict[str, Any], reader: Reader
) -> list[dict[str, str]]:
    """Replay the pre-insert half of the create lifecycle, without writes."""
    try:
        await validate_document(engine, entity_key, values)
    except errors.DomainError as exc:
        return _problems(exc, reader)
    return []


def _problems(exc: errors.DomainError, reader: Reader) -> list[dict[str, str]]:
    """What the engine or a module has against a row."""
    return [reader.named(entry) for entry in explain(exc, language=reader.language)]


async def _stored_upload(engine: EngineHandle, job_id: UUID) -> ParsedFile:
    """The file of an import that has not run yet."""
    # Read again: another request may have run it, and the wait may have been
    # for an erasure that took the upload.
    job = await access.visible_job(engine, job_id, kind="import")
    if job["status"] == "expired" or _expired(job):
        raise errors.ValidationError(
            f"The file of import {job_id} was deleted: upload it again",
            field_errors=[{"field": "job", "message": "the uploaded file expired"}],
        )
    # "running" is retryable: runs are synchronous, so it can only be left
    # behind by a previous attempt that raised (which rolled its own writes
    # back, including its status update).
    if job["status"] not in ("preview", "failed", "running"):
        raise errors.ValidationError(
            f"Import {job_id} already ran (status {job['status']})",
            field_errors=[{"field": "job", "message": "this import already ran"}],
        )
    raw = await tables.get_job_file(engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id)
    if raw is None:
        raise errors.ValidationError(
            f"Import {job_id} has no stored file",
            field_errors=[{"field": "job", "message": "the uploaded file expired"}],
        )
    return parse.parse_file(str(job.get("file_name") or "upload.csv"), raw)


def _check_targets(column_mapping: Mapping[str, str | None], fields: list[dict[str, Any]]) -> None:
    """Refuse a mapping to a field that is not there or not the caller's to write."""
    unknown = sorted(
        {name for name in column_mapping.values() if name is not None}
        - {field["name"] for field in fields}
    )
    if unknown:
        raise errors.ValidationError(
            f"Invalid mapping: unknown or non-writable field(s) {', '.join(unknown)}",
            field_errors=[
                {"field": name, "message": "unknown or non-writable field"} for name in unknown
            ],
        )


# ---------------------------------------------------------------------------
# Import run (the second call: confirmed mapping + options)
# ---------------------------------------------------------------------------
async def run_import(
    engine: EngineHandle,
    entity_key: str,
    job_id: UUID,
    *,
    reader: Reader,
    column_mapping: dict[str, str | None],
    mode: str = "create",
    key_field: str | None = None,
    on_missing: str = "error",
    on_error: str = "collect",
    atomic: bool = False,
) -> dict[str, Any]:
    """Run the confirmed import row by row through the write path.

    ``reader.writing`` says how the file is written. What it leaves open is not
    suggested here: then only values count that everybody reads alike.
    """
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
    await access.visible_job(engine, job_id, kind="import", entity_key=entity_key)
    # The upload may be days old: whoever runs it needs the right now.
    right = "create" if mode == "create" else "write"
    await access.require_import(engine, entity_key, right=right)
    await hold_off_erasure(engine.tx.connection, tenant_id=engine.tenant_id, module=MODULE)
    if not await tables.lock_job(
        engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id
    ):  # A second click, or another tab. Its rows would be there twice.
        raise errors.ConflictError(
            f"Import {job_id} is running already", code="import_export.error.running"
        )
    parsed = await _stored_upload(engine, job_id)
    reader = replace(reader, comma_separated=parsed.delimiter == ",")
    fields = await access.importable_fields(engine, entity_key)
    fields_by_name = {field["name"]: field for field in fields}
    _check_targets(column_mapping, fields)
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
    refuse_what_misleads(
        understand(
            mapped_columns(parsed, column_mapping, fields_by_name),
            reader.writing,
            language=reader.language,
        )
    )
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
    cells_of_row = dict(parsed.rows)
    built = [
        (lineno, *build_values(column_mapping, parsed.columns, cells, fields_by_name, reader))
        for lineno, cells in parsed.rows
    ]
    if mode == "create" or on_missing == "create":
        await lock_new_documents(
            engine, entity_key, [values for _, values, cell_errors in built if not cell_errors]
        )
    try:
        for lineno, values, cell_errors in built:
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
                            reader=reader,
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
                                reader=reader,
                            )
                except errors.DomainError as exc:
                    problems = _problems(exc, reader)
                    outcome = None
            else:
                outcome = None
            if problems:
                failed += 1
                failures.append(
                    {
                        "row": lineno,
                        "cells": cells_of_row[lineno],
                        "errors": problems,
                    }
                )
                if on_error == "fail":
                    raise _ImportFailed
            elif outcome == "updated":
                updated += 1
            else:
                created += 1
    except _ImportFailed as exc:
        # Raising rolls the request transaction back: no row from this run
        # persists (atomic and on_error=fail both abort the whole import),
        # the job row reverts to its pre-run status so the run stays
        # retryable, and the 400 below carries the row-level detail.
        stopped = failures[-1]
        reason = stopped["errors"][0]["message"]
        raise errors.ValidationError(
            f"Import stopped at row {stopped['row']}: {reason}",
            code="import_export.error.stopped",
            params={"row": str(stopped["row"]), "reason": reason},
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
            + [as_written(cell, reader.writing) for cell in item["cells"][: len(parsed.columns)]]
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
                    [str(item["row"]), reader.say("import_export.report.left_out"), "", ""]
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
        shown={
            "right": right,
            "fields": sorted({name for name in column_mapping.values() if name is not None}),
        },
        total_rows=len(parsed.rows),
        done_rows=created + updated,
        failed_rows=failed,
        summary=summary,
        expires_at=limits.result_expiry(),
    )
    return {
        "job_id": str(job_id),
        "status": "done",
        "summary": summary,
        "has_error_report": error_report is not None,
    }


class _ImportFailed(Exception):
    """Internal stop signal for ``on_error=fail`` (and atomic) imports."""


async def _apply_row(
    engine: EngineHandle,
    entity_key: str,
    values: dict[str, Any],
    *,
    mode: str,
    key_field: str | None,
    on_missing: str,
    key_cache: dict[str, tuple[UUID, int]],
    reader: Reader,
) -> str:
    """Create or update one row; return ``"created"`` or ``"updated"``."""
    if mode == "create" or key_field is None:
        await create_document(engine, entity_key, dict(values))
        return "created"
    key_value = values.get(key_field)
    if key_value is None:
        raise errors.ValidationError(
            f"Update needs {key_field!r} on every row",
            field_errors=[
                {"field": key_field, "message": "this field is required", "code": "required"}
            ],
        )
    cache_key = f"{key_field}={key_value}"
    cached = key_cache.get(cache_key)
    if cached is None:
        found = await _find_by_key(engine, entity_key, key_field, key_value)
        if found is None:
            if on_missing == "create":
                await create_document(engine, entity_key, dict(values))
                return "created"
            raise errors.NotFound(
                f"Unknown {entity_key} with {key_field} {key_value!r}",
                code="import_export.error.no_record",
                params={
                    "field": reader.labels.get(key_field, key_field),
                    "value": str(key_value),
                },
            )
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
# Export (list path → sanitized file on the job row)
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
    """Read the list as it is at one moment and store the sanitized result file."""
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
    own_only = await access.require_export(engine, entity_key)
    await hold_off_erasure(engine.tx.connection, tenant_id=engine.tenant_id, module=MODULE)
    header = _chosen_columns(columns, *await access.exportable_columns(engine, entity_key))
    job = await tables.create_job(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        kind="export",
        entity_key=entity_key,
        requested_by=engine.user_id,
        params={
            "columns": header,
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
    total = 0
    try:
        # In one statement, not in pages: a record that is edited in between
        # would move to a page already read. It is also the shortest way, and
        # this transaction keeps old row versions alive as long as it runs.
        items, truncated = await read_at_once(
            engine,
            entity_key,
            filters=_narrowed(filters, own_only),
            fields=header,
            order_by=order_by,
            limit=limit,
        )
        numbers = await access.columns_of_type(engine, entity_key, NUMBER_TYPES)
        moments = await access.columns_of_type(engine, entity_key, frozenset({"datetime"}))
        moments |= {"created_at", "modified_at"}
        rows = [
            [
                _export_cell(item.get(column), number=column in numbers, moment=column in moments)
                for column in header
            ]
            for item in items
        ]
        total = len(rows)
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
        shown=await access.shown_by_export(
            engine,
            entity_key,
            fields=header,
            ids=[str(item["id"]) for item in items],
            filters=filters,
            order_by=order_by,
        ),
        total_rows=total,
        done_rows=total,
        summary={"rows": total, "format": file_format, "truncated": truncated},
        expires_at=limits.result_expiry(),
    )
    return {
        "job_id": str(job["id"]),
        "status": "done",
        "summary": {"rows": total, "format": file_format, "truncated": truncated},
    }


def _chosen_columns(columns: list[str] | None, usual: list[str], allowed: list[str]) -> list[str]:
    """The file's columns, or a 400: none chosen, or one that never leaves.

    A column that is internal, hidden from the caller or made up reads the same.
    """
    if columns is None:
        return usual
    if not columns:
        raise errors.ValidationError(
            "Choose at least one column to export",
            field_errors=[{"field": "columns", "message": "choose at least one column"}],
        )
    refused = sorted(set(columns) - set(allowed))
    if refused:
        raise errors.ValidationError(
            f"Cannot export {', '.join(repr(name) for name in refused)}: no such column",
            field_errors=[
                {"field": "columns", "message": f"no such column: {name}"} for name in refused
            ],
        )
    return list(dict.fromkeys(columns))


def _narrowed(filters: str | None, own_only: dict[str, Any] | None) -> str | None:
    """The list's filters, within the caller's own records where only those may leave."""
    if own_only is None:
        return filters
    if not filters:
        return json.dumps(own_only)
    try:
        return json.dumps({"and": [json.loads(filters), own_only]})
    except ValueError:
        return filters  # The list refuses it with its own message.


def _export_cell(value: Any, *, number: bool = False, moment: bool = False) -> str:
    """A value so that an import reads the same one again, in any language."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if number:
        return write_number(Decimal(str(value)))
    if moment or isinstance(value, datetime):
        return iso_text(value)
    if isinstance(value, dict | list):
        return json.dumps(value, default=str)
    return str(value)


# ---------------------------------------------------------------------------
# Owned downloads (error reports and exports)
# ---------------------------------------------------------------------------
async def download_result(
    engine: EngineHandle, job_id: UUID, *, kind: str, entity_key: str | None = None
) -> tuple[str, str, bytes]:
    """``(name, content_type, bytes)`` of a finished file the caller may have.

    Not theirs, not finished, expired, or showing something they may not see
    any more: all of it reads as 404, never 403, so job ids tell nothing.
    """
    job = await access.visible_job(engine, job_id, kind=kind, entity_key=entity_key)
    data = (
        await tables.get_job_result(engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id)
        if await _available(engine, job)
        else None
    )
    if data is None:
        raise errors.NotFound(f"Unknown {kind} {job_id}")
    return (
        str(job["result_name"] or "download"),
        str(job["result_type"] or "application/octet-stream"),
        data,
    )


async def job_status(
    engine: EngineHandle, job_id: UUID, *, kind: str, entity_key: str
) -> dict[str, Any]:
    """A job the caller may see; ``available`` says whether they may have its file now."""
    job = await access.visible_job(engine, job_id, kind=kind, entity_key=entity_key)
    return {**job, "available": await _available(engine, job)}


async def _available(engine: EngineHandle, job: dict[str, Any]) -> bool:
    """Whether the job has a finished file that the caller may still have."""
    if job["status"] != "done" or job["result_bytes"] is None or _expired(job):
        return False
    shown = await tables.get_shown(
        engine.tx.connection, tenant_id=engine.tenant_id, job_id=UUID(job["id"])
    )
    return await access.may_still_see(engine, job, shown)


def _expired(job: dict[str, Any]) -> bool:
    return datetime.fromisoformat(job["expires_at"]) <= datetime.now(UTC)


async def forget_files(connection: Any, *, tenant_id: UUID) -> None:
    """Delete every file of the tenant, uploads included, whoever's it is.

    For anonymization (the ``import_export.forget_files`` feature): a file
    about another record can show the person too, so all of them go. Transfers
    under way end first, and new ones wait for the caller's transaction, so
    call this before changing any record.
    """
    await wait_for_files(connection, tenant_id=tenant_id, module=MODULE)
    await tables.forget_jobs(connection, tenant_id=tenant_id, overdue_only=False)


def _jsonable_key(value: Any) -> Any:
    """Render a coerced key value JSON-safe for the list filter DSL."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _jsonable(values: dict[str, Any]) -> dict[str, Any]:
    """Render coerced values preview-safe (Decimal/UUID/datetime → text)."""
    out: dict[str, Any] = {}
    for key, value in values.items():
        if isinstance(value, datetime):
            out[key] = short_text(value)
        elif isinstance(value, (Decimal, UUID)):
            out[key] = str(value)
        elif isinstance(value, (date, time)):
            out[key] = value.isoformat()
        else:
            out[key] = value
    return out
