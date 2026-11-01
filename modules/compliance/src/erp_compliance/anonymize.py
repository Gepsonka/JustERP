"""Personal data anonymization: dry-run preview plus irreversible execute (issue #71).

Anonymization replaces every ``personal_data`` field value in scope with a
type-aware, non-reversible placeholder (fixed markers, never a hash of the
original -- low-entropy values like phone numbers must not be
brute-forceable), then scrubs the same values from ``audit.change_log``
JSON diffs (the version history reads from the audit trail: no separate
store exists). Search indexes need no scrubbing: the platform keeps none
for these fields (no FTS columns, no stored title or activity caches --
versions and the timeline derive from the audit trail). Out of scope and
listed in the operator docs: notification deliveries, print-job snapshots
and rendered PDFs, outbox event payloads, comment and free-text bodies,
and attachments unless explicitly requested.

Immutability (section 19): submitted documents and ledger entries are
protected by triggers; the anonymization path is the ONLY exception -- a
transaction-local ``compliance.anonymization`` GUC the trigger honours
solely for ``personal_data`` columns and custom keys (platform migration
0056), set here only after the Tenant Admin check in the API layer. Every
other column of a submitted document stays immutable during the run
(ledger amounts included), proven by the pgTAP suite. Every execution is
audited in the append-only ``compliance.anonymization_log`` (who, when,
scope, entity, counts, field NAMES -- never values).

Irreversible means irreversible: no soft-delete, no undo. The test suite
proves the original value is unrecoverable from the row, the audit diffs
and the version history.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors

from erp_compliance import tables as compliance_tables
from erp_compliance.service import _cancel_requested, _link_targets, _qi

__all__ = [
    "AnonymizationCancelled",
    "build_preview",
    "execute_run",
    "placeholder_for",
]

#: Fixed marker for text-like personal values (never a hash of the original).
REDACTED_TEXT: Final = "[redacted]"

#: How many ids resolve per page while enumerating a scope.
_SCOPE_PAGE: Final = 200

#: Preview tokens live 30 minutes; execute re-verifies the preview anyway.
PREVIEW_TTL_MINUTES: Final = 30


class AnonymizationCancelled(RuntimeError):
    """The tenant cancelled the run between entities (status persisted)."""


def placeholder_for(
    field_type: str, *, nullable: bool, options: dict[str, Any] | None
) -> tuple[Any, bool]:
    """Type-aware, non-reversible placeholder for one personal field.

    Returns ``(value, skipped)``: fixed markers per type (never derived
    from the original, so low-entropy values cannot be brute-forced back),
    ``None`` for nullable fields where the absence of a value is the
    cleanest redaction. ``skipped`` is True when the field cannot be
    replaced safely (relations that must stay non-null, virtual fields):
    the run reports those instead of breaking referential integrity.
    """
    options = options or {}
    if field_type in ("data", "text", "long_text", "rich_text", "email"):
        return REDACTED_TEXT, False
    if field_type in ("int", "decimal", "currency", "percent", "quantity"):
        return 0, False
    if field_type == "check":
        return False, False
    if field_type == "date":
        return date(1970, 1, 1), False
    if field_type == "datetime":
        return datetime(1970, 1, 1, tzinfo=UTC), False
    if field_type == "time":
        return time(0, 0), False
    if field_type == "select":
        if nullable:
            return None, False
        choices = options.get("choices")
        if isinstance(choices, list) and choices:
            return choices[0], False
        return REDACTED_TEXT, False
    if field_type == "multi_select":
        if nullable:
            return None, False
        return [], False
    if field_type in ("link", "dynamic_link"):
        if nullable:
            return None, False
        return None, True
    if field_type == "json":
        if nullable:
            return None, False
        return REDACTED_TEXT, False
    return None, True


def _confirmation_phrase(total_rows: int) -> str:
    """The typed phrase execute requires (shown with the preview)."""
    unit = "ROW" if total_rows == 1 else "ROWS"
    return "ANONYMIZE " + str(total_rows) + " " + unit


def _canonical_preview(scope: dict[str, Any], counts: dict[str, Any]) -> str:
    """Canonical preview rendering the execute hash binds to."""
    return json.dumps({"scope": scope, "counts": counts}, sort_keys=True, separators=(",", ":"))


def _preview_hash(scope: dict[str, Any], counts: dict[str, Any]) -> str:
    """Content hash tying the execute confirmation to one exact preview."""
    return hashlib.sha256(_canonical_preview(scope, counts).encode("utf-8")).hexdigest()


async def _enabled_entity_keys(connection: Any, tenant_id: UUID) -> set[str]:
    """Entity keys in export scope (kernel plus enabled modules)."""
    return {item["key"] for item in await list_export_entities(connection, tenant_id)}


async def _resolve_ids(
    engine: Any, scope: dict[str, Any]
) -> dict[str, list[UUID]]:
    """Resolve a scope to per-entity document ids (permission-checked).

    ``document``: the one document (404 when missing, hidden or foreign).
    ``entity``: every row of one entity, optionally narrowed by a filter
    DSL string (enumerated through the list endpoint, so record rules
    apply). ``subject``: the document plus its child rows plus the rows
    that link to it (one hop through the metadata link graph).
    """
    from erp_api.resource.read import list_documents, read_document

    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    kind = scope.get("kind")
    if kind == "document":
        entity_key = str(scope.get("entity", ""))
        try:
            document_id = UUID(str(scope.get("document_id", "")))
        except ValueError as exc:
            raise errors.ValidationError(
                "Invalid document_id " + str(scope.get("document_id")) + " for anonymization",
                field_errors=[{"field": "document_id", "message": "must be a UUID"}],
            ) from exc
        await read_document(engine, entity_key, document_id)
        return {entity_key: [document_id]}
    if kind == "entity":
        entity_key = str(scope.get("entity", ""))
        filters = scope.get("filters")
        if filters is not None and not isinstance(filters, str):
            raise errors.ValidationError(
                "Invalid filters for anonymization scope",
                field_errors=[{"field": "filters", "message": "must be a filter DSL string"}],
            )
        ids: list[UUID] = []
        cursor: str | None = None
        while True:
            page = await list_documents(
                engine,
                entity_key,
                filters=filters,
                fields="id",
                order_by=None,
                limit=_SCOPE_PAGE,
                cursor=cursor,
            )
            ids.extend(UUID(str(item["id"])) for item in page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        return {entity_key: ids}
    if kind == "subject":
        entity_key = str(scope.get("entity", ""))
        try:
            document_id = UUID(str(scope.get("document_id", "")))
        except ValueError as exc:
            raise errors.ValidationError(
                "Invalid document_id " + str(scope.get("document_id")) + " for anonymization",
                field_errors=[{"field": "document_id", "message": "must be a UUID"}],
            ) from exc
        await read_document(engine, entity_key, document_id)
        from erp_core.metadata.compiler import get_compiled_entity, sql_column_map

        resolved: dict[str, list[UUID]] = {entity_key: [document_id]}
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=tenant_id, entity_key=entity_key
        )
        for field_name, child_key in sql_column_map(compiled)["children"].items():
            child_compiled, _ = await get_compiled_entity(
                engine.tx, tenant_id=tenant_id, entity_key=str(child_key)
            )
            schema, _, table = child_compiled.table.partition(".")
            rows = await connection.fetch(
                "SELECT id FROM " + _qi(schema) + "." + _qi(table)
                + " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = $3"
                + " AND deleted_at IS NULL",
                tenant_id,
                document_id,
                field_name,
            )
            if rows:
                resolved.setdefault(str(child_key), []).extend(row["id"] for row in rows)
        for target in await _link_targets(connection, tenant_id, entity_key):
            linked_ids: list[UUID] = []
            cursor = None
            while True:
                page = await list_documents(
                    engine,
                    target["entity"],
                    filters=json.dumps(
                        {"field": target["field"], "op": "=", "value": str(document_id)}
                    ),
                    fields="id",
                    order_by=None,
                    limit=_SCOPE_PAGE,
                    cursor=cursor,
                )
                linked_ids.extend(UUID(str(item["id"])) for item in page["items"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            if linked_ids:
                resolved.setdefault(target["entity"], []).extend(linked_ids)
        return resolved
    raise errors.ValidationError(
        "Invalid anonymization scope kind " + repr(kind),
        field_errors=[{"field": "kind", "message": "expected document, entity or subject"}],
    )


async def _personal_columns(
    engine: Any, entity_key: str
) -> tuple:
    """Personal column fields, personal custom fields and skips for one entity."""
    from erp_core.metadata.compiler import get_compiled_entity

    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    schema, _, table = compiled.table.partition(".")
    columns: list[tuple] = []
    custom: list[tuple] = []
    skipped: list[str] = []
    for field in compiled.fields:
        if not field.personal_data:
            continue
        nullable = not field.required
        value, skip = placeholder_for(
            field.type, nullable=nullable, options=dict(field.options or {})
        )
        if skip:
            skipped.append(field.name)
            continue
        if field.storage == "custom":
            custom.append((field.name, value))
        elif field.type not in ("table", "computed", "attachment", "image"):
            columns.append((field.name, value))
        else:
            skipped.append(field.name)
    return schema, table, columns, custom, skipped


async def build_preview(engine: Any, scope: dict[str, Any]) -> dict[str, Any]:
    """Dry-run preview: per-entity rows plus per-field non-null counts.

    Never writes. The counts (plus the scope) hash into the confirmation
    token execute must replay, so a changed dataset fails closed instead
    of anonymizing something the admin never reviewed.
    """
    connection = engine.tx.connection
    resolved = await _resolve_ids(engine, scope)
    entities: dict[str, Any] = {}
    total = 0
    for entity_key in sorted(resolved):
        ids = resolved[entity_key]
        schema, table, columns, custom, skipped = await _personal_columns(engine, entity_key)
        field_counts: dict[str, int] = {}
        if ids and (columns or custom):
            column_names = [name for name, _ in columns]
            select_list = ", ".join([_qi("id")] + [_qi(name) for name in column_names])
            if custom:
                select_list += ", custom"
            for start in range(0, len(ids), _SCOPE_PAGE):
                chunk = ids[start : start + _SCOPE_PAGE]
                rows = await connection.fetch(
                    "SELECT " + select_list + " FROM " + _qi(schema) + "." + _qi(table)
                    + " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
                    engine.tenant_id,
                    chunk,
                )
                for row in rows:
                    for name, _ in columns:
                        if row[name] is not None:
                            field_counts[name] = field_counts.get(name, 0) + 1
                    if custom:
                        try:
                            custom_doc = (
                                json.loads(row["custom"])
                                if isinstance(row["custom"], str)
                                else dict(row["custom"] or {})
                            )
                        except (json.JSONDecodeError, ValueError, TypeError):
                            custom_doc = {}
                        for name, _ in custom:
                            if custom_doc.get(name) is not None:
                                field_counts[name] = field_counts.get(name, 0) + 1
        entities[entity_key] = {
            "rows": len(ids),
            "fields": dict(sorted(field_counts.items())),
            "personal_fields": sorted(
                [name for name, _ in columns] + [name for name, _ in custom] + skipped
            ),
            "skipped": sorted(skipped),
        }
        total += len(ids)
    counts = {"entities": entities, "total_rows": total}
    return {
        "counts": counts,
        "confirmation": _confirmation_phrase(total),
        "hash": _preview_hash(scope, counts),
    }


async def execute_run(
    engine: Any,
    run_id: UUID,
    *,
    confirmation: str,
    s3: Any = None,
    s3_settings: Any = None,
) -> dict[str, Any]:
    """Execute a previewed anonymization run, irreversibly (issue #71).

    Verifies the run is still a live preview, the typed confirmation
    matches, and the dataset still hashes to the previewed counts --
    anything else fails closed with 409. Then replaces every personal
    value in scope (GUC-gated, the ONLY trigger exception), scrubs the
    audit diffs, optionally deletes attachments, and appends the audit
    rows. Raises :class:`AnonymizationCancelled` on tenant cancel.
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    user_id = engine.user_id
    try:
        run = await compliance_tables.get_run(connection, tenant_id=tenant_id, run_id=run_id)
    except compliance_tables.RunNotFound as exc:
        raise errors.NotFound("Unknown anonymization run " + str(run_id)) from exc
    if run["status"] == "cancelled":
        raise AnonymizationCancelled(str(run_id))
    if run["status"] != "preview":
        raise errors.ValidationError(
            "Anonymization run " + str(run_id) + " already executed",
            field_errors=[{"field": "run", "message": "preview, confirm, then execute once"}],
        )
    if run["expires_at"] and datetime.fromisoformat(str(run["expires_at"])) < datetime.now(UTC):
        await compliance_tables.fail_run(
            connection, tenant_id=tenant_id, run_id=run_id, error="preview expired"
        )
        raise errors.ConflictError("Anonymization preview expired: build a new preview")
    if not confirmation or confirmation != run["confirmation"]:
        raise errors.ValidationError(
            "Confirmation phrase does not match the preview",
            field_errors=[{"field": "confirmation", "message": "type the shown phrase exactly"}],
        )
    scope = dict(run["scope"])
    resolved = await _resolve_ids(engine, scope)
    fresh = await build_preview(engine, scope)
    if fresh["hash"] != run["preview_hash"]:
        await compliance_tables.fail_run(
            connection, tenant_id=tenant_id, run_id=run_id, error="preview is stale"
        )
        raise errors.ConflictError(
            "Dataset changed since the preview: review and confirm a new preview"
        )
    if await _cancel_requested(tenant_id, job_id=run_id, kind="anonymize"):
        await compliance_tables.cancel_run(connection, tenant_id=tenant_id, run_id=run_id)
        raise AnonymizationCancelled(str(run_id))
    await compliance_tables.start_run(connection, tenant_id=tenant_id, run_id=run_id)

    result_entities: dict[str, Any] = {}
    affected: dict[str, list[UUID]] = {}
    total_rows = 0
    try:
        for entity_key in sorted(resolved):
            if await _cancel_requested(tenant_id, job_id=run_id, kind="anonymize"):
                await compliance_tables.cancel_run(
                    connection, tenant_id=tenant_id, run_id=run_id
                )
                raise AnonymizationCancelled(str(run_id))
            schema, table, columns, custom, skipped = await _personal_columns(engine, entity_key)
            ids = resolved[entity_key]
            rows_done = 0
            # The ONLY trigger exception (platform migration 0056): this GUC
            # lets exactly the personal_data columns and custom keys change
            # on submitted and cancelled rows, with docstatus pinned. The
            # API layer sets it only after the Tenant Admin check, and the
            # setting is transaction-local: commit or rollback clears it.
            await connection.execute(
                "SELECT set_config('compliance.anonymization', $1, true)", entity_key
            )
            try:
                for start in range(0, len(ids), _SCOPE_PAGE):
                    chunk = ids[start : start + _SCOPE_PAGE]
                    old_rows = await _fetch_personal_rows(
                        connection, tenant_id, schema, table, column_names(columns), chunk
                    )
                    for old in old_rows:
                        replacements = _replacements(old, columns, custom)
                        if not replacements[0] and not replacements[1]:
                            continue
                        await _update_personal_row(
                            connection, tenant_id, user_id, schema, table, old["id"], replacements
                        )
                        affected.setdefault(entity_key, []).append(old["id"])
                        rows_done += 1
                    await _report_run_progress(tenant_id, run_id=run_id)
            finally:
                await connection.execute("SELECT set_config('compliance.anonymization', '', true)")
            scrubbed = await _scrub_audit_diffs(
                connection, tenant_id, affected.get(entity_key, []), columns, custom
            )
            fields = sorted(
                [name for name, _ in columns] + [name for name, _ in custom] + skipped
            )
            await compliance_tables.log_execution(
                connection,
                tenant_id=tenant_id,
                run_id=run_id,
                requested_by=user_id,
                scope=scope,
                entity_key=entity_key,
                document_id=ids[0] if len(ids) == 1 and scope.get("kind") != "entity" else None,
                rows_affected=rows_done,
                fields=fields,
            )
            result_entities[entity_key] = {
                "rows": rows_done,
                "fields": sorted([name for name, _ in columns] + [name for name, _ in custom]),
                "skipped": sorted(skipped),
                "audit_rows_scrubbed": scrubbed,
            }
            total_rows += rows_done
        attachments_deleted = 0
        if scope.get("include_attachments"):
            attachments_deleted = await _delete_scope_attachments(
                engine, affected, s3=s3, s3_settings=s3_settings
            )
        result = {
            "entities": result_entities,
            "total_rows": total_rows,
            "attachments_deleted": attachments_deleted,
        }
        await compliance_tables.finish_run(
            connection, tenant_id=tenant_id, run_id=run_id, result=result
        )
        return await compliance_tables.get_run(connection, tenant_id=tenant_id, run_id=run_id)
    except (AnonymizationCancelled, errors.DomainError):
        raise
    except Exception as exc:
        await compliance_tables.fail_run(
            connection, tenant_id=tenant_id, run_id=run_id, error=str(exc)
        )
        raise


def column_names(columns: list) -> list:
    """Column names of the personal column replacements."""
    return [name for name, _ in columns]


async def _fetch_personal_rows(
    connection: Any,
    tenant_id: UUID,
    schema: str,
    table: str,
    column_names_list: list,
    chunk: list[UUID],
) -> list:
    """Fetch one chunk with the personal columns plus custom payload."""
    select_list = ", ".join([_qi("id")] + [_qi(name) for name in column_names_list] + ["custom"])
    rows = await connection.fetch(
        "SELECT " + select_list + " FROM " + _qi(schema) + "." + _qi(table)
        + " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
        tenant_id,
        chunk,
    )
    out = []
    for row in rows:
        old_values: dict[str, Any] = {}
        for name in column_names_list:
            old_values[name] = row[name]
        try:
            custom_doc = (
                json.loads(row["custom"])
                if isinstance(row["custom"], str)
                else dict(row["custom"] or {})
            )
        except (json.JSONDecodeError, ValueError, TypeError):
            custom_doc = {}
        old_values["_custom"] = custom_doc
        out.append({"id": row["id"], "_old_values": old_values})
    return out


def _replacements(
    old: dict, columns: list, custom: list
) -> tuple:
    """Split one row's personal values into column and custom replacements.

    Assignments whose old value is already NULL and whose placeholder is
    NULL are left out, so a row with nothing to redact keeps its audit
    trail quiet (no UPDATE, no audit row, no version bump).
    """
    old_values = old.get("_old_values", {})
    custom_doc = dict(old_values.get("_custom", {}))
    column_sets = [
        (name, value)
        for name, value in columns
        if old_values.get(name) is not None or value is not None
    ]
    custom_sets = [
        (name, value) for name, value in custom if custom_doc.get(name) is not None
    ]
    return column_sets, custom_sets, custom_doc


async def _update_personal_row(
    connection: Any,
    tenant_id: UUID,
    user_id: UUID,
    schema: str,
    table: str,
    row_id: UUID,
    replacements: tuple,
) -> None:
    """Replace one row's personal values (GUC-gated: the trigger allows it)."""
    columns, custom, custom_doc = replacements
    sets: list = []
    params: list[Any] = []
    for name, value in columns:
        params.append(_to_db(value))
        sets.append(_qi(name) + " = $" + str(len(params)))
    if custom:
        merged = dict(custom_doc)
        for name, value in custom:
            merged[name] = _to_json(value)
        params.append(json.dumps(merged))
        sets.append("custom = $" + str(len(params)) + "::jsonb")
    params.extend([user_id, tenant_id, row_id])
    await connection.execute(
        "UPDATE " + _qi(schema) + "." + _qi(table)
        + " SET " + ", ".join(sets)
        + ", version = version + 1, modified_at = now(),"
        + " modified_by = $" + str(len(params) - 2)
        + " WHERE tenant_id = $" + str(len(params) - 1)
        + " AND id = $" + str(len(params)),
        *params,
    )


def _to_db(value: Any) -> Any:
    """Render a placeholder for asyncpg (dates pass through natively)."""
    if isinstance(value, Decimal):
        return float(value)
    return value


def _to_json(value: Any) -> Any:
    """Render a placeholder JSON-safe for the ``custom`` payload."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


async def _report_run_progress(tenant_id: UUID, *, run_id: UUID) -> None:
    """Heartbeat a running anonymization where pollers can see it (side channel)."""
    async with _side_connection(tenant_id) as conn:
        await compliance_tables.report_run_progress(conn, tenant_id=tenant_id, run_id=run_id)


async def _scrub_audit_diffs(
    connection: Any,
    tenant_id: UUID,
    doc_ids: list,
    columns: list,
    custom: list,
) -> int:
    """Replace personal old values inside ``audit.change_log`` diffs.

    Update diffs name their field (``{field: {old, new}}``): the personal
    field's ``old`` becomes the placeholder. Insert/delete diffs carry the
    whole row: personal column keys and personal custom keys become the
    placeholder. Precise per-field scrubbing -- never a blind
    find-and-replace, so unrelated values that happen to match stay
    untouched. Returns the number of audit rows rewritten.
    """
    if not doc_ids:
        return 0
    column_ph = {name: _to_json(value) for name, value in columns}
    custom_ph = {name: _to_json(value) for name, value in custom}
    rewritten = 0
    for start in range(0, len(doc_ids), _SCOPE_PAGE):
        chunk = doc_ids[start : start + _SCOPE_PAGE]
        rows = await connection.fetch(
            "SELECT id, action, document_id, diff FROM audit.change_log"
            " WHERE tenant_id = $1 AND document_id = ANY($2::uuid[])",
            tenant_id,
            chunk,
        )
        for row in rows:
            try:
                diff = (
                    json.loads(row["diff"])
                    if isinstance(row["diff"], str)
                    else dict(row["diff"])
                )
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if not isinstance(diff, dict):
                continue
            new_diff, changed = _scrub_one(
                str(row["action"]), diff, column_ph, custom_ph
            )
            if changed:
                await connection.execute(
                    "UPDATE audit.change_log SET diff = $1::jsonb WHERE id = $2",
                    json.dumps(new_diff),
                    row["id"],
                )
                rewritten += 1
    return rewritten


def _scrub_one(
    action: str, diff: dict, column_ph: dict, custom_ph: dict
) -> tuple:
    """Scrub one audit diff; return ``(diff, changed)``."""
    changed = False
    if action == "update":
        for field, placeholder in column_ph.items():
            node = diff.get(field)
            if isinstance(node, dict) and ("old" in node or "new" in node):
                if node.get("old") != placeholder or node.get("new") != placeholder:
                    diff[field] = {"old": placeholder, "new": placeholder}
                    changed = True
        node = diff.get("custom")
        if isinstance(node, dict):
            for part in ("old", "new"):
                payload = node.get(part)
                if isinstance(payload, dict):
                    for key, placeholder in custom_ph.items():
                        if key in payload and payload[key] != placeholder:
                            payload[key] = placeholder
                            changed = True
    else:
        for field, placeholder in column_ph.items():
            if field in diff and diff[field] != placeholder:
                diff[field] = placeholder
                changed = True
        payload = diff.get("custom")
        if isinstance(payload, dict):
            for key, placeholder in custom_ph.items():
                if key in payload and payload[key] != placeholder:
                    payload[key] = placeholder
                    changed = True
    return diff, changed


async def _delete_scope_attachments(
    engine: Any, affected: dict, *, s3: Any = None, s3_settings: Any = None
) -> int:
    """Delete the scope's attachment blobs and rows (explicit request only).

    Attachments are the one store the anonymization touches beyond the
    database, and only when the scope asked for it: objects are deleted
    best-effort from S3, rows move to ``deleted`` so the file disappears
    from the UI and from future exports. Returns the rows retired.
    """
    from erp_core.storage import delete_object, get_s3_client, s3_settings_from_env

    doc_ids: list[UUID] = []
    for ids in affected.values():
        doc_ids.extend(ids)
    if not doc_ids:
        return 0
    if s3_settings is None:
        s3_settings = s3_settings_from_env()
    if s3 is None:
        s3 = get_s3_client(s3_settings)
    connection = engine.tx.connection
    rows = await connection.fetch(
        "SELECT id, storage_key FROM core.attachment"
        " WHERE tenant_id = $1 AND parent_id = ANY($2::uuid[]) AND status = 'attached'",
        engine.tenant_id,
        doc_ids,
    )
    if not rows:
        return 0
    for row in rows:
        try:
            delete_object(s3, s3_settings.bucket, str(row["storage_key"]))
        except Exception:
            pass
    await connection.execute(
        "UPDATE core.attachment SET status = 'deleted', deleted_at = now(),"
        " updated_at = now() WHERE id = ANY($1::uuid[])",
        [row["id"] for row in rows],
    )
    return len(rows)
