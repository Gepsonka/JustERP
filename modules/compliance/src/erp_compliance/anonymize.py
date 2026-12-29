"""Personal data anonymization: dry-run preview plus irreversible execute (issue #71).

Anonymization replaces every ``personal_data`` value in scope with a
type-aware, non-reversible placeholder, then scrubs the same values from
``audit.change_log`` JSON diffs (the version history reads from the audit
trail: no separate store exists). Search indexes need no scrubbing: the
platform keeps none for these fields (no FTS columns, no stored title or
activity caches -- versions and the timeline derive from the audit
trail). Out of scope and listed in the operator docs: rendered PDFs and
labels, comment and free-text bodies, the customer's data on invoices,
earlier compliance exports until retention, the server's log, and
attachments unless explicitly requested.

Values of deleted custom fields go from every row in scope, and from its
history, whether they were personal or not: nobody can tell any more, and a new
field of the same name would show them again (issue #482).

Copies in files go with the run, all of the tenant's, because a file about
anything can show the person: list exports, uploads and error reports of
import_export, and report files of reporting. A module that is switched off
is not reached. The preview and the result name it (``files_left``), and it
deletes its files itself when it is switched on again. The records of entities made
in the app are not reached either, which both name too (``entities_left_out``).

So do the answers that the API keeps for repeated requests
(``core.idempotency_key``), if they hold a record in scope: a request that is
repeated later is not carried out again, but its answer is gone (issue #550).
And so do the other copies of the records: events, the errors of their handlers,
webhook deliveries, notifications and emails
(:mod:`erp_core.kernel.record_copies`), prints that wait, and saved list filters
that lead to the person (:mod:`erp_compliance.saved_filters`; issue #568).
This includes the copies of records that are kept, see below.

Records that the company must keep as they were issued, such as invoices, stay
until their time is over (:mod:`erp_compliance.copies`, issue #527). So do their
files, and in their history the values that they still show; any other personal
value goes from it. The preview and the result name them. :mod:`erp_compliance.kept`
erases them later.

Immutability (section 19): submitted documents and ledger entries are
protected by the kernel's lifecycle write hooks; the anonymization path
is the ONLY exception -- a transaction-local ``app.anonymize_entity``
setting those hooks honour solely for ``personal_data`` columns and custom
keys and values of deleted custom fields
(``erp_core.kernel.document_guards``), set here only after the Tenant Admin
check in the API layer. The service writes a unique random
marker per row for unique or required fields (nullable fields become
NULL, which never collides), so unique indexes can never abort a run.
Every other column of a submitted document stays immutable during the
run (ledger amounts included), proven by the kernel's rule tests. Every
execution is audited in the append-only
``compliance.anonymization_log`` (who, when, scope shape, entity,
counts, field NAMES -- never values).

Scopes store only the filter SHAPE (fields and operators, never values),
so a personal value used to select rows can never end up permanently in
a job or log row.

Irreversible means irreversible: no soft-delete, no undo. The test suite
proves the original value is unrecoverable from the row, the audit diffs
and the version history.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.db import EngineConnection
from erp_core.sdk import (
    NOW,
    In,
    Increment,
    Table,
    audit_scrub,
    documents_of,
    forget_copies,
    live_custom_fields,
    lock_records,
    update,
    update_where,
)
from erp_core.tables import ATTACHMENT, CHANGE_LOG

from erp_compliance import common, copies, limits, linked, rows
from erp_compliance import tables as compliance_tables
from erp_compliance.saved_filters import delete_filters, filters_about

__all__ = [
    "FORGET_FILES",
    "REDACTED_TEXT",
    "AnonymizationCancelled",
    "build_preview",
    "erase",
    "execute_run",
    "files_left",
    "placeholder_for",
]

#: Modules that keep files of records, with the feature that deletes them.
FORGET_FILES: Final = {
    "import_export": "import_export.forget_files",
    "reporting": "reporting.forget_files",
}

REDACTED_TEXT: Final = common.REDACTED_TEXT


class AnonymizationCancelled(RuntimeError):
    """The tenant cancelled the run between entities (status persisted)."""


@dataclass(frozen=True)
class PersonalColumn:
    """One personal column field and how to replace it."""

    name: str
    field_type: str
    nullable: bool
    unique: bool
    options: dict[str, Any]


@dataclass(frozen=True)
class PersonalCustom:
    """One personal custom key and how to replace it."""

    name: str
    nullable: bool
    field_type: str


@dataclass(frozen=True)
class EntityPersonals:
    """Everything anonymizable on one entity: columns, custom keys, skips."""

    schema: str
    table: str
    columns: tuple[PersonalColumn, ...]
    custom: tuple[PersonalCustom, ...]
    skipped: tuple[str, ...]
    #: Every custom field there is, with the time the tenant added it (``None``
    #: for a module's). All other custom values are those of deleted fields.
    live_custom: Mapping[str, datetime | None]

    def owns(self, name: str, at: datetime) -> bool:
        """Whether a custom value written at ``at`` belongs to the field of its name."""
        if name not in self.live_custom:
            return False
        since = self.live_custom[name]
        return since is None or since <= at


def placeholder_for(
    field_type: str,
    *,
    nullable: bool,
    unique: bool,
    options: dict[str, Any] | None,
    row_key: str = "",
) -> tuple[common.Placeholder, bool]:
    """Type-aware, non-reversible placeholder for one personal field.

    Returns ``(value, skipped)``. Nullable fields become NULL (which never
    collides, not even under a unique index). Non-nullable fields on a
    unique column -- or required fields whose fixed marker could collide
    with a sibling row -- get a unique marker per row, derived from the
    row id (deterministic, so reruns and the audit scrub reproduce it;
    never derived from the original value, so low-entropy values cannot
    be brute-forced back). ``skipped`` is True when the field cannot be
    replaced safely (relations that must stay non-null, virtual fields):
    the run reports those instead of breaking referential integrity.
    """
    options = options or {}
    # Row-stable unique markers: derived from the row id (sha256, stable
    # across processes), so every row of a unique column gets a distinct
    # marker and the audit scrub reproduces the exact same value for the
    # same row. Never derived from the original value.
    digest = hashlib.sha256(row_key.encode()).hexdigest() if row_key else secrets.token_hex(16)
    marker = "redacted-" + digest[:12]
    if field_type in ("table", "computed", "attachment", "image"):
        return None, True
    if nullable:
        return None, False
    if field_type in ("data", "text", "long_text", "rich_text", "email"):
        if unique:
            return marker, False
        return REDACTED_TEXT, False
    if field_type in ("int", "decimal", "currency", "percent", "quantity"):
        if unique:
            if field_type == "int":
                # int4 columns cannot hold the wider marker range.
                return int(digest[:12], 16) % 2_000_000_000, False
            return int(digest[:12], 16) % 10**12, False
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
        choices = options.get("choices")
        if isinstance(choices, list) and choices:
            if unique:
                index = int(digest[:12], 16) % len(choices)
                return choices[index], False
            return choices[0], False
        if unique:
            return marker, False
        return REDACTED_TEXT, False
    if field_type == "multi_select":
        return [], False
    if field_type in ("link", "dynamic_link"):
        return None, True
    if field_type == "json":
        if unique:
            return marker, False
        return REDACTED_TEXT, False
    return None, True


def _value_type_name(value: Any) -> str:
    """JSON type name of a filter value (shape only, never the value)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _sanitize_filter_shape(node: Any) -> Any:
    """Filter DSL with every ``value`` replaced by its type name."""
    if isinstance(node, list):
        return [_sanitize_filter_shape(item) for item in node]
    if not isinstance(node, dict):
        return node
    shape: dict[str, Any] = {}
    for key, item in node.items():
        if key == "value":
            shape["value_type"] = _value_type_name(item)
        else:
            shape[key] = _sanitize_filter_shape(item)
    return shape


def sanitize_scope(scope: dict[str, Any]) -> dict[str, Any]:
    """Scope safe for permanent storage: filter shape only, never values.

    ``kind``, ``entity``, ``document_id`` and ``include_attachments`` pass
    through (surrogate ids are not personal data); ``filters`` keeps the
    fields and operators with every value replaced by its type name, so a
    personal value used to select rows can never sit in a job or log row.
    """
    clean: dict[str, Any] = {
        "kind": scope.get("kind"),
        "entity": scope.get("entity"),
        "include_attachments": bool(scope.get("include_attachments", False)),
    }
    if scope.get("document_id") is not None:
        clean["document_id"] = str(scope["document_id"])
    if scope.get("filters") is not None:
        raw = scope["filters"]
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            raise errors.ValidationError(
                "Invalid filters for anonymization scope",
                field_errors=[{"field": "filters", "message": "must be a filter DSL string"}],
            ) from exc
        clean["filters"] = _sanitize_filter_shape(parsed)
    return clean


def _confirmation_phrase(total_rows: int) -> str:
    """The typed phrase execute requires (shown with the preview)."""
    unit = "ROW" if total_rows == 1 else "ROWS"
    return "ANONYMIZE " + str(total_rows) + " " + unit


def _canonical_preview(
    scope: dict[str, Any], counts: dict[str, Any], identity: dict[str, Any]
) -> str:
    """Canonical preview rendering the execute hash binds to."""
    return json.dumps(
        {"scope": scope, "counts": counts, "identity": identity},
        sort_keys=True,
        separators=(",", ":"),
    )


def _preview_hash(scope: dict[str, Any], counts: dict[str, Any], identity: dict[str, Any]) -> str:
    """Content hash tying the execute confirmation to one exact preview."""
    return hashlib.sha256(_canonical_preview(scope, counts, identity).encode("utf-8")).hexdigest()


async def _unique_columns(connection: EngineConnection, schema: str, table: str) -> set[str]:
    """Single columns guarded by a unique index (plain and ``lower()``)."""
    rows = await connection.fetch(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = $1 AND tablename = $2",
        schema,
        table,
    )
    unique: set[str] = set()
    for row in rows:
        definition = str(row["indexdef"])
        if "UNIQUE" not in definition.upper():
            continue
        match = re.search(r"\((.*)\)\s*$", definition)
        if match is None:
            continue
        columns = match.group(1)
        # Plain single column: ("email") or (email).
        simple = re.fullmatch(r'\s*"?(?P<name>[A-Za-z_][A-Za-z0-9_]*)"?\s*', columns)
        if simple is not None:
            unique.add(simple.group("name"))
            continue
        # Expression index on lower(col): (lower((email)::text)).
        lowered = re.fullmatch(
            r"\s*lower\(\(?\"?(?P<name>[A-Za-z_][A-Za-z0-9_]*)\"?(?:::text)?\)?(?:::text)?\)\s*",
            columns,
        )
        if lowered is not None:
            unique.add(lowered.group("name"))
    return unique


async def _resolve_ids(
    engine: common.EngineHandle, scope: dict[str, Any]
) -> tuple[dict[str, list[UUID]], list[str]]:
    """Resolve a scope to record ids by entity (permission-checked).

    ``document``: the one document (404 when missing, hidden or foreign).
    ``entity``: every record of one entity, optionally narrowed by a filter
    DSL string (enumerated through the list endpoint, so record rules
    apply). ``subject``: the document plus the records that link to it (one
    hop through the compiled metadata link graph), deleted ones too: they, or
    at least their history, still hold the values. Otherwise deleted records
    are out of scope and documented as such. Each document brings the rows of
    all its tables (issue #599).

    Returns ``(resolved, skipped_entities)``: per-entity id lists plus
    the linked entities the caller may not read (left out, never failed).
    """
    documents, skipped = await _resolve_documents(engine, scope)
    return await rows.with_rows(engine, documents), skipped


async def _resolve_documents(
    engine: common.EngineHandle, scope: dict[str, Any]
) -> tuple[dict[str, list[UUID]], list[str]]:
    """What :func:`_resolve_ids` describes, without the rows of the documents."""
    from erp_core.sdk import read_document

    kind = scope.get("kind")
    common.refuse_made_entity(str(scope.get("entity", "")))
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
        return {entity_key: [document_id]}, []
    if kind == "entity":
        entity_key = str(scope.get("entity", ""))
        filters = scope.get("filters")
        if filters is not None:
            await _reject_personal_filter(engine, entity_key, filters)
        if filters is not None and not isinstance(filters, str):
            raise errors.ValidationError(
                "Invalid filters for anonymization scope",
                field_errors=[{"field": "filters", "message": "must be a filter DSL string"}],
            )
        ids: list[UUID] = []
        async for page in common.paged_list(
            engine, entity_key, filters=filters, fields="id", page_size=limits.SCOPE_PAGE_ROWS
        ):
            ids.extend(UUID(str(item["id"])) for item in page)
        return {entity_key: ids}, []
    if kind == "subject":
        skipped: list[str] = []
        entity_key = str(scope.get("entity", ""))
        try:
            document_id = UUID(str(scope.get("document_id", "")))
        except ValueError as exc:
            raise errors.ValidationError(
                "Invalid document_id " + str(scope.get("document_id")) + " for anonymization",
                field_errors=[{"field": "document_id", "message": "must be a UUID"}],
            ) from exc
        await read_document(engine, entity_key, document_id)
        resolved: dict[str, list[UUID]] = {entity_key: [document_id]}
        for target in await common.link_targets(engine, entity_key):
            try:
                linked_ids: list[UUID] = []
                async for page in common.paged_list(
                    engine,
                    target.entity,
                    filters=json.dumps(
                        {"field": target.field, "op": "=", "value": str(document_id)}
                    ),
                    fields="id",
                    page_size=limits.SCOPE_PAGE_ROWS,
                ):
                    linked_ids.extend(UUID(str(item["id"])) for item in page)
            except (errors.NotFound, errors.PermissionDenied):
                skipped.append(target.entity)
                continue
            linked_ids += await linked.deleted_rows(engine, target, document_id)
            if linked_ids:
                # A record can name the document in more than one field.
                resolved[target.entity] = list(
                    dict.fromkeys(resolved.get(target.entity, []) + linked_ids)
                )
        return resolved, skipped
    raise errors.ValidationError(
        "Invalid anonymization scope kind " + repr(kind),
        field_errors=[{"field": "kind", "message": "expected document, entity or subject"}],
    )


def _filter_fields(node: Any) -> set[str]:
    """Field names referenced by a filter DSL tree."""
    found: set[str] = set()
    if isinstance(node, list):
        for item in node:
            found |= _filter_fields(item)
    elif isinstance(node, dict):
        field = node.get("field")
        if isinstance(field, str) and field:
            found.add(field)
        for key, item in node.items():
            if key != "field":
                found |= _filter_fields(item)
    return found


async def _reject_personal_filter(
    engine: common.EngineHandle, entity_key: str, filters: str
) -> None:
    """Refuse anonymization filters on personal data (fail closed, with guidance).

    A personal value in the filter would otherwise sit in the run scope;
    the shape-only store cannot re-enumerate it, and silently dropping the
    value would change the meaning. Scope data-subject lookups by document
    id or by non-personal fields instead.
    """
    try:
        parsed = json.loads(filters)
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        raise errors.ValidationError(
            "Invalid filters for anonymization scope",
            field_errors=[{"field": "filters", "message": "must be a filter DSL string"}],
        ) from exc
    compiled = await _compiled(engine, entity_key)
    personal = {fld.name for fld in compiled.fields if fld.personal_data}
    flagged = sorted(set(_filter_fields(parsed)) & personal)
    if flagged:
        raise errors.ValidationError(
            "Anonymization scope must not filter on personal data: "
            + ", ".join(flagged)
            + " (use a subject scope or non-personal fields)",
            field_errors=[
                {"field": name, "message": "personal fields cannot select anonymization scope"}
                for name in flagged
            ],
        )


async def _compiled(engine: common.EngineHandle, entity_key: str) -> Any:
    """Compiled metadata for one entity (404 for unknown entities)."""
    from erp_core.metadata.compiler import get_compiled_entity

    try:
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
    except errors.NotFound as exc:
        raise errors.NotFound("Unknown entity " + entity_key) from exc
    return compiled


async def _personals(engine: common.EngineHandle, entity_key: str) -> EntityPersonals:
    """Personal column fields, personal custom fields and skips for one entity."""
    connection = engine.tx.connection
    compiled = await _compiled(engine, entity_key)
    schema, _, table = compiled.table.partition(".")
    unique = await _unique_columns(connection, schema, table)
    columns: list[PersonalColumn] = []
    custom: list[PersonalCustom] = []
    skipped: list[str] = []
    for fld in compiled.fields:
        if not fld.personal_data:
            continue
        if fld.storage == "custom":
            custom.append(
                PersonalCustom(name=fld.name, nullable=not fld.required, field_type=fld.type)
            )
        elif fld.type in ("table", "computed", "attachment", "image", "link", "dynamic_link"):
            # Relations must keep pointing somewhere and virtual fields
            # have no stored value: report instead of breaking integrity.
            skipped.append(fld.name)
        else:
            columns.append(
                PersonalColumn(
                    name=fld.name,
                    field_type=fld.type,
                    nullable=not fld.required,
                    unique=fld.name in unique,
                    options=dict(fld.options or {}),
                )
            )
    return EntityPersonals(
        schema=schema,
        table=table,
        columns=tuple(columns),
        custom=tuple(custom),
        skipped=tuple(skipped),
        live_custom=await live_custom_fields(
            connection, tenant_id=engine.tenant_id, entity_key=entity_key
        ),
    )


async def build_preview(engine: common.EngineHandle, scope: dict[str, Any]) -> dict[str, Any]:
    """Dry-run preview: per-entity rows plus per-field non-null counts.

    Never writes. The counts plus the sorted id set hash into the
    confirmation token execute must replay, so a changed dataset fails
    closed instead of anonymizing something the admin never reviewed.
    """
    resolved, skipped = await _resolve_ids(engine, scope)
    kept = await copies.kept_records(engine, resolved)
    counts, ids_by_entity, fingerprints, max_created = await _count_preview(engine, resolved, kept)
    counts["skipped_entities"] = skipped
    # The hash binds the SANITIZED scope plus the identity set: execute
    # replays the stored shape and recomputes the same identity, so
    # preview and execute hash identically by construction.
    clean = sanitize_scope(scope)
    identity = {"ids": ids_by_entity, "fingerprints": fingerprints, "max_created": max_created}
    return {
        "counts": counts,
        "ids": ids_by_entity,
        "kept_ids": {entity: sorted(map(str, records)) for entity, records in kept.items()},
        "identity": identity,
        "confirmation": _confirmation_phrase(counts["total_rows"]),
        "hash": _preview_hash(clean, counts, identity),
    }


async def _count_preview(
    engine: common.EngineHandle,
    resolved: dict[str, list[UUID]],
    kept_by_entity: Mapping[str, Mapping[UUID, copies.Kept]],
) -> tuple[dict[str, Any], dict[str, list[str]], dict[str, Any], dict[str, str]]:
    """Count preview rows plus the identity set execute re-verifies.

    Returns ``(counts, ids, fingerprints, max_created)``: per-entity
    rows and non-null field counts, the sorted id set, per-row
    ``(version, modified_at)`` fingerprints, and the newest ``created_at``
    per entity. Execute recomputes all four from the stored ids: deleted
    rows, edited rows and rows created after the preview all fail closed.
    """
    connection = engine.tx.connection
    entities: dict[str, Any] = {}
    ids_by_entity: dict[str, list[str]] = {}
    fingerprints: dict[str, Any] = {}
    max_created: dict[str, str] = {}
    total = 0
    stays_by_entity = await copies.with_rows(engine, kept_by_entity)
    for entity_key in sorted(resolved):
        ids = resolved[entity_key]
        kept, stays = kept_by_entity.get(entity_key, {}), stays_by_entity.get(entity_key, {})
        ids_by_entity[entity_key] = sorted(str(item) for item in ids)
        personals = await _personals(engine, entity_key)
        table_max = await connection.fetchval(
            "SELECT max(created_at) FROM "
            + common.qi(personals.schema)
            + "."
            + common.qi(personals.table)
            + " WHERE tenant_id = $1",
            engine.tenant_id,
        )
        if table_max is not None:
            max_created[entity_key] = str(table_max)
        field_counts: dict[str, int] = {}
        deleted_counts: dict[str, int] = {}
        entity_fingerprints: dict[str, list[Any]] = {}
        if ids:
            column_names = [col.name for col in personals.columns]
            select_list = ", ".join(
                [common.qi("id"), common.qi("version"), common.qi("modified_at")]
                + [common.qi(name) for name in column_names]
                + ["custom", "created_at"]
            )
            for start in range(0, len(ids), limits.SCOPE_PAGE_ROWS):
                chunk = ids[start : start + limits.SCOPE_PAGE_ROWS]
                rows = await connection.fetch(
                    "SELECT "
                    + select_list
                    + " FROM "
                    + common.qi(personals.schema)
                    + "."
                    + common.qi(personals.table)
                    + " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
                    engine.tenant_id,
                    chunk,
                )
                for row in rows:
                    entity_fingerprints[str(row["id"])] = [
                        int(row["version"]),
                        str(row["modified_at"]),
                    ]
                    for name in column_names:
                        if row[name] is not None and row["id"] not in stays:
                            field_counts[name] = field_counts.get(name, 0) + 1
                    custom_doc = common.parse_custom(row["custom"])
                    for custom in personals.custom:
                        if row["id"] not in stays and custom_doc.get(custom.name) is not None:
                            field_counts[custom.name] = field_counts.get(custom.name, 0) + 1
                    for name in common.deleted_field_values(custom_doc, personals.live_custom):
                        deleted_counts[name] = deleted_counts.get(name, 0) + 1
        fingerprints[entity_key] = dict(sorted(entity_fingerprints.items()))
        entities[entity_key] = {
            "rows": len(ids) - len(stays),
            "kept": copies.named(kept),
            "kept_rows": len(kept),
            "fields": dict(sorted(field_counts.items())),
            "deleted_fields": dict(sorted(deleted_counts.items())),
            "personal_fields": sorted(
                [col.name for col in personals.columns]
                + [custom.name for custom in personals.custom]
                + list(personals.skipped)
            ),
            "skipped": sorted(personals.skipped),
        }
        total += len(ids) - len(stays)
    counts = {"entities": entities, "total_rows": total}
    return counts, ids_by_entity, fingerprints, max_created


async def describe_record(
    engine: common.EngineHandle, scope: dict[str, Any]
) -> dict[str, Any] | None:
    """Which record a document or subject scope names, for the person to check."""
    if scope.get("kind") == "entity":
        return None
    from erp_core.sdk import read_document

    entity_key = str(scope["entity"])
    document = await read_document(engine, entity_key, UUID(str(scope["document_id"])))
    title_field = (await _compiled(engine, entity_key)).title_field
    title = document.get(title_field) if title_field else None
    return {
        "id": str(scope["document_id"]),
        "name": document.get("name"),
        "title": None if title is None else str(title),
    }


async def files_left(engine: common.EngineHandle) -> list[str]:
    """Modules whose files this run can not delete: switched off after having been in use."""
    off = [
        module
        for module, feature in FORGET_FILES.items()
        if not await engine.features.available(feature)
    ]
    rows = await engine.tx.connection.fetch(
        "SELECT module FROM meta.tenant_module"
        " WHERE tenant_id = $1 AND module = ANY($2::text[]) ORDER BY module",
        engine.tenant_id,
        off,
    )
    return [str(row["module"]) for row in rows]


async def _require_confirmed(
    engine: common.EngineHandle,
    confirmed: dict[str, Any] | None,
    run: dict[str, Any],
) -> None:
    """Refuse unless what the person confirmed is what the run previewed.

    The stored scope keeps only the shape of the filters, so for filters the
    confirmed ones are resolved again and must select the previewed rows.
    """
    mismatch = confirmed is None or sanitize_scope(confirmed) != sanitize_scope(dict(run["scope"]))
    if confirmed is not None and not mismatch and confirmed.get("filters") is not None:
        resolved, _ = await _resolve_ids(engine, confirmed)
        ids = {key: sorted(str(item) for item in value) for key, value in resolved.items()}
        mismatch = ids != (run.get("preview") or {}).get("ids")
    if mismatch:
        raise errors.ConflictError(
            "What you confirmed is not what was previewed: preview again before executing"
        )


async def execute_run(
    engine: common.EngineHandle,
    run_id: UUID,
    *,
    confirmation: str,
    confirmed: dict[str, Any] | None,
    s3: Any = None,
    s3_settings: Any = None,
) -> dict[str, Any]:
    """Execute a previewed anonymization run, irreversibly (issue #71).

    Claims the preview atomically, locks every record in scope and re-verifies
    the dataset (sorted id set included): anything the preview did not cover
    fails closed with 409, a save this waited for too. Nobody can save the
    records from then on, so what is written back is what is stored. Then
    replaces every personal value in scope (setting-gated, the ONLY exception
    of the write hooks), scrubs the audit diffs, optionally deletes
    attachments, and appends the audit rows -- all in the request transaction,
    so a failure rolls everything back and the log never claims erasures that
    did not happen. Raises
    :class:`AnonymizationCancelled` on tenant cancel.
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    try:
        run = await compliance_tables.get_run(connection, tenant_id=tenant_id, run_id=run_id)
    except compliance_tables.RunNotFound as exc:
        raise errors.NotFound("Unknown anonymization run " + str(run_id)) from exc
    if run["status"] == "cancelled":
        raise errors.ConflictError(
            "Anonymization run " + str(run_id) + " was cancelled before execute"
        )
    if run["status"] != "preview":
        raise errors.ValidationError(
            "Anonymization run " + str(run_id) + " already executed",
            field_errors=[{"field": "run", "message": "preview, confirm, then execute once"}],
        )
    if run["expires_at"] and datetime.fromisoformat(str(run["expires_at"])) < datetime.now(UTC):
        raise errors.ConflictError("Anonymization preview expired: build a new preview")
    if not confirmation or confirmation != run["confirmation"]:
        raise errors.ValidationError(
            "Confirmation phrase does not match the preview",
            field_errors=[{"field": "confirmation", "message": "type the shown phrase exactly"}],
        )
    await _require_confirmed(engine, confirmed, run)
    scope = sanitize_scope(dict(run["scope"]))
    if await common.cancel_requested(tenant_id, job_id=run_id, kind="anonymize"):
        await compliance_tables.cancel_run(connection, tenant_id=tenant_id, run_id=run_id)
        raise AnonymizationCancelled(str(run_id))
    # Atomic claim through the side channel: exactly one executor leaves
    # preview (concurrent executes serialize on the row lock; losers see
    # no row and get 409). The claim must commit at once because the
    # failure path below writes this row through the side channel too;
    # claiming in the request transaction deadlocked the request against
    # its own uncommitted claim.
    claimed = await common.write_job(tenant_id, "claim_run", run_id=run_id)
    if claimed is None:
        raise errors.ConflictError(
            "Anonymization run " + str(run_id) + " is already claimed: fetch it for the result"
        )
    # Execute operates exactly on the previewed ids (stored in the run):
    # the hash binds the sorted id set, so swapped rows fail closed, and
    # new matching rows are never swept in unreviewed.
    stored = run.get("preview") or {}
    stored_ids = stored.get("ids", {})
    resolved: dict[str, list[UUID]] = {
        entity: [UUID(item) for item in ids] for entity, ids in stored_ids.items()
    }
    if not resolved:
        raise errors.ConflictError("Preview has no stored id set: review and confirm a new preview")
    try:
        # Copies of the old values. First, before this run locks any record: they
        # wait for transfers under way, which may need the same records.
        for feature in FORGET_FILES.values():
            await engine.features.call(feature, connection, tenant_id=tenant_id)
        await lock_records(connection, tenant_id=tenant_id, records=resolved)
        await _require_unchanged(engine, run, resolved, scope)
        result = await erase(engine, run_id, resolved, scope, s3=s3, s3_settings=s3_settings)
    except AnonymizationCancelled:
        raise
    except errors.DomainError as exc:
        # Terminal failure state, no half-claim: the main transaction
        # rolls back, so the log never claims erasures that did not
        # happen; the side-channel status lets operators see it.
        await common.write_job(tenant_id, "fail_run", run_id=run_id, error=cause(exc))
        raise
    except Exception as exc:
        # Terminal failure state only (no audit rows): the main
        # transaction rolls back, so the log never claims erasures that
        # did not happen; the side-channel status lets operators see it.
        await common.write_job(tenant_id, "fail_run", run_id=run_id, error=cause(exc))
        raise
    await compliance_tables.finish_run(
        connection, tenant_id=tenant_id, run_id=run_id, result=result
    )
    return await compliance_tables.get_run(connection, tenant_id=tenant_id, run_id=run_id)


async def _require_unchanged(
    engine: common.EngineHandle,
    run: dict[str, Any],
    resolved: dict[str, list[UUID]],
    scope: dict[str, Any],
) -> None:
    """Refuse unless the records, locked by now, are still those of the preview (409)."""
    kept = await copies.kept_records(engine, resolved)
    counts, ids, fingerprints, max_created = await _count_preview(engine, resolved, kept)
    counts["skipped_entities"] = run["preview"].get("skipped_entities", [])
    identity = {"ids": ids, "fingerprints": fingerprints, "max_created": max_created}
    if _preview_hash(scope, counts, identity) != run["preview_hash"]:
        raise errors.ConflictError(
            "Dataset changed since the preview: review and confirm a new preview"
        )


def cause(exc: Exception) -> str:
    """What the run says about its failure for good: never the message, which can quote a record.

    Whoever started the run has the message in the answer.
    """
    return getattr(exc, "code", None) or type(exc).__name__


async def erase(
    engine: common.EngineHandle,
    run_id: UUID,
    resolved: dict[str, list[UUID]],
    scope: dict[str, Any],
    *,
    s3: Any,
    s3_settings: Any,
) -> dict[str, Any]:
    """Everything a run erases (main transaction); returns the run's result."""
    entities: dict[str, Any] = {}
    affected: dict[str, dict[UUID, dict[str, Any]]] = {}
    erased: dict[str, list[str]] = {}
    for entity_key in resolved:
        personals = await _personals(engine, entity_key)
        erased[entity_key] = [
            *(column.name for column in personals.columns),
            *(custom.name for custom in personals.custom),
        ]
    kept = await copies.kept_records(engine, resolved)
    stays = await copies.with_rows(engine, kept)
    # Before the values go: afterwards nobody can tell which filters look for them.
    filters = await filters_about(engine, resolved, erased)
    total_rows = await _execute_resolved(
        engine, run_id, resolved, scope, entities, affected, kept, stays
    )
    removed_scrubbed = await _scrub_removed_rows(engine, resolved)
    await _touch_documents_of_rows(engine, affected)
    filters_deleted = await delete_filters(
        engine.tx.connection, tenant_id=engine.tenant_id, found=filters
    )
    # Prints that wait would still show the old values.
    await engine.features.call(
        "printing.end_waiting", engine.tx.connection, tenant_id=engine.tenant_id
    )
    await engine.features.call(
        "labels.end_waiting", engine.tx.connection, tenant_id=engine.tenant_id
    )
    # Stored answers, events, deliveries, notifications. After the last change to a
    # record, so that whoever still reads old values cannot store them any more.
    await forget_copies(engine.tx.connection, tenant_id=engine.tenant_id, records=resolved)
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    if scope.get("include_attachments"):
        # Last: a file cannot be brought back when a later step fails.
        # Driven by the scope's id set, not by rewritten rows: a repeat
        # execute whose values are already NULL still owns the documents.
        # A kept record keeps its files: one may be the document as issued.
        without_kept = {
            entity: [item for item in ids if item not in stays.get(entity, {})]
            for entity, ids in resolved.items()
        }
        deleted, failed = await _delete_scope_attachments(
            engine, without_kept, s3=s3, s3_settings=s3_settings
        )
    return {
        "entities": entities,
        "total_rows": total_rows,
        "removed_rows_scrubbed": removed_scrubbed,
        "saved_filters_deleted": filters_deleted,
        "kept_rows": sum(len(records) for records in kept.values()),
        "attachments_deleted": deleted,
        "attachments_failed": failed,
        "files_left": await files_left(engine),
        "entities_left_out": await common.entities_left_out(engine),
        "modules_off": await copies.modules_off(engine),
    }


async def _touch_documents_of_rows(
    engine: common.EngineHandle, affected: Mapping[str, Mapping[UUID, Any]]
) -> None:
    """Raise the version of the documents of which only rows were rewritten.

    A form holds the rows and saves them all with the document's version. One
    that was opened before the run would put the old values back.
    """
    connection, tenant_id = engine.tx.connection, engine.tenant_id
    documents = await documents_of(connection, tenant_id=tenant_id, records=affected)
    for entity_key, ids in sorted(documents.items()):
        untouched = sorted(ids - affected.get(entity_key, {}).keys())
        if not untouched:
            continue
        changes = {"version": Increment(1), "modified_at": NOW, "modified_by": engine.user_id}
        name = (await _compiled(engine, entity_key)).table
        table = Table(name, columns=tuple(changes), register=False)
        await update_where(connection, table, changes, {"id": In(untouched)}, tenant_id=tenant_id)


async def _execute_resolved(
    engine: common.EngineHandle,
    run_id: UUID,
    resolved: dict[str, list[UUID]],
    scope: dict[str, Any],
    result_entities: dict[str, Any],
    affected: dict[str, dict[UUID, dict[str, Any]]],
    kept_by_entity: Mapping[str, Mapping[UUID, copies.Kept]],
    stays_by_entity: Mapping[str, Mapping[UUID, copies.Kept]],
) -> int:
    """Replace every personal value in the resolved id sets (one savepoint each).

    ``affected`` gets the new values by document. Records in ``stays_by_entity``
    only lose the values of deleted custom fields, which are no part of the
    document, and the history that they don't show.
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    user_id = engine.user_id
    total_rows = 0
    for entity_key in sorted(resolved):
        if await common.cancel_requested(tenant_id, job_id=run_id, kind="anonymize"):
            await compliance_tables.cancel_run(connection, tenant_id=tenant_id, run_id=run_id)
            raise AnonymizationCancelled(str(run_id))
        personals = await _personals(engine, entity_key)
        ids = resolved[entity_key]
        kept, stays = kept_by_entity.get(entity_key, {}), stays_by_entity.get(entity_key, {})
        shown: dict[UUID, dict[str, Any]] = {}
        rows_done = 0
        deleted_counts: dict[str, int] = {}
        # The only exception to the lifecycle write hooks: this
        # setting lets exactly the personal_data columns and custom
        # keys change on submitted and cancelled rows, with docstatus
        # pinned. Set per entity, cleared after; the API layer sets it
        # only after the Tenant Admin check, and the setting is
        # transaction-local: commit or rollback clears it.
        await connection.execute(
            "SELECT set_config($1, $2, true)", common.ANONYMIZE_SETTING, entity_key
        )
        try:
            # One savepoint per entity: a failing entity rolls back only
            # its own writes, and the outer transaction (with the log
            # rows) rolls back as a whole on any error -- nothing is ever
            # half-claimed. The reset lives outside the savepoint: after
            # a rollback to savepoint the transaction is healthy again,
            # while resetting on the aborted savepoint itself masked the
            # real error behind "current transaction is aborted".
            async with connection.transaction():
                for start in range(0, len(ids), limits.SCOPE_PAGE_ROWS):
                    chunk = ids[start : start + limits.SCOPE_PAGE_ROWS]
                    old_rows = await _fetch_personal_rows(connection, tenant_id, personals, chunk)
                    for old in old_rows:
                        column_sets, custom_sets, custom_doc, used = _replacements(old, personals)
                        deleted = common.deleted_field_values(custom_doc, personals.live_custom)
                        if old["id"] in stays:
                            column_sets, custom_sets = [], []
                            live = {k: v for k, v in custom_doc.items() if k not in deleted}
                            shown[old["id"]] = live | old["_old_values"]
                        if not column_sets and not custom_sets and not deleted:
                            continue
                        for name in deleted:
                            deleted_counts[name] = deleted_counts.get(name, 0) + 1
                        await _update_personal_row(
                            connection,
                            tenant_id,
                            user_id,
                            personals,
                            old["id"],
                            column_sets,
                            custom_sets,
                            custom_doc,
                            deleted,
                        )
                        affected.setdefault(entity_key, {})[old["id"]] = used
                        rows_done += 1
                # The audit log's append-only hook lets exactly this scrub
                # rewrite old diffs (``audit_scrub``), and only their
                # ``diff``. Every in-scope document is scrubbed --
                # rewritten or not -- so cleared-earlier values leave no
                # history behind either.
                used_by_doc = affected.get(entity_key, {})
                with audit_scrub():
                    scrubbed = await _scrub_audit_diffs(
                        connection,
                        tenant_id,
                        {doc_id: used_by_doc.get(doc_id, {}) for doc_id in ids},
                        personals,
                        shown,
                    )
        finally:
            if not connection.is_closed():
                await connection.execute(
                    "SELECT set_config($1, '', true)", common.ANONYMIZE_SETTING
                )
        fields = sorted(
            [col.name for col in personals.columns]
            + [custom.name for custom in personals.custom]
            + list(personals.skipped)
            + list(deleted_counts)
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
            "kept": copies.named(kept),
            "kept_rows": len(kept),
            "fields": sorted(
                [col.name for col in personals.columns]
                + [custom.name for custom in personals.custom]
            ),
            "skipped": sorted(personals.skipped),
            "deleted_fields": dict(sorted(deleted_counts.items())),
            "audit_rows_scrubbed": scrubbed,
        }
        total_rows += rows_done
    return total_rows


async def _fetch_personal_rows(
    connection: EngineConnection,
    tenant_id: UUID,
    personals: EntityPersonals,
    chunk: list[UUID],
) -> list[dict[str, Any]]:
    """Fetch one chunk with the personal columns plus custom payload (rows this run locked)."""
    column_names = [col.name for col in personals.columns]
    select_list = ", ".join(
        [common.qi("id")] + [common.qi(name) for name in column_names] + ["custom"]
    )
    rows = await connection.fetch(
        "SELECT "
        + select_list
        + " FROM "
        + common.qi(personals.schema)
        + "."
        + common.qi(personals.table)
        + " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
        tenant_id,
        chunk,
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        old_values: dict[str, Any] = {name: row[name] for name in column_names}
        old_values["_custom"] = common.parse_custom(row["custom"])
        out.append({"id": row["id"], "_old_values": old_values})
    return out


def _replacements(
    old: dict[str, Any], personals: EntityPersonals
) -> tuple[list[tuple[str, Any]], list[tuple[str, Any]], dict[str, Any], dict[str, Any]]:
    """Split one row's personal values into column and custom replacements.

    Placeholders resolve per row (unique markers derive from the row id,
    so every row of a unique column gets a distinct marker). Assignments
    whose old value is NULL and whose placeholder is NULL are left out,
    so a row with nothing to redact keeps its audit trail quiet (no
    UPDATE, no audit row, no version bump). Returns the sets plus the
    per-field values used, so the audit scrub writes the exact same
    markers.
    """
    row_key = str(old.get("id", ""))
    old_values = old.get("_old_values", {})
    custom_doc = dict(old_values.get("_custom", {}))
    column_sets: list[tuple[str, Any]] = []
    used: dict[str, Any] = {}
    for col in personals.columns:
        value, skip = placeholder_for(
            col.field_type,
            nullable=col.nullable,
            unique=col.unique,
            options=dict(col.options),
            row_key=row_key,
        )
        if skip:
            # A type the placeholder cannot replace safely (non-nullable
            # relation, virtual field): never write NULL into it here.
            continue
        if old_values.get(col.name) is None and value is None:
            continue
        column_sets.append((col.name, value))
        used[col.name] = value
    custom_sets: list[tuple[str, Any]] = []
    for custom_def in personals.custom:
        value, _ = placeholder_for(
            custom_def.field_type, nullable=custom_def.nullable, unique=False, options=None
        )
        if custom_doc.get(custom_def.name) is None and value is None:
            continue
        custom_sets.append((custom_def.name, value))
        used[custom_def.name] = value
    return column_sets, custom_sets, custom_doc, used


async def _update_personal_row(
    connection: EngineConnection,
    tenant_id: UUID,
    user_id: UUID,
    personals: EntityPersonals,
    row_id: UUID,
    column_sets: list[tuple[str, Any]],
    custom_sets: list[tuple[str, Any]],
    custom_doc: dict[str, Any],
    deleted: Mapping[str, Any],
) -> None:
    """Replace one row's personal values and drop those of ``deleted`` fields.

    Setting-gated: the lifecycle rule allows it.
    """
    values: dict[str, Any] = {name: _to_db(value) for name, value in column_sets}
    if custom_sets or deleted:
        merged = {name: value for name, value in custom_doc.items() if name not in deleted}
        for name, value in custom_sets:
            merged[name] = _to_json(value)
        values["custom"] = json.dumps(merged)
    values |= {"version": Increment(1), "modified_at": NOW, "modified_by": user_id}
    table = Table(f"{personals.schema}.{personals.table}", columns=values, register=False)
    await update(connection, table, row_id, values, tenant_id=tenant_id)


def _to_db(value: common.Placeholder) -> common.Placeholder:
    """Render a placeholder for asyncpg (dates pass through natively)."""
    return value


def _to_json(value: Any) -> common.JsonValue:
    """Render a placeholder JSON-safe for the ``custom`` payload."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    return str(value)


def _scrub_markers(
    doc_id: str, personals: EntityPersonals, used: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Placeholder for every personal field of one document (rewritten or not).

    Starts from the markers actually written (exact for unique per-row
    values), then fills every other personal field deterministically, so
    history is scrubbed even for rows that needed no UPDATE (already
    NULL) or cleared earlier. Skipped types stay out.
    """
    column_names = {col.name for col in personals.columns}
    custom_names = {custom.name for custom in personals.custom}
    column_ph = {
        name: _to_json(value)
        for name, value in used.items()
        if name in column_names and name not in custom_names
    }
    custom_ph = {name: _to_json(value) for name, value in used.items() if name in custom_names}
    for col in personals.columns:
        if col.name in column_ph or col.name in custom_ph:
            continue
        value, skip = placeholder_for(
            col.field_type,
            nullable=col.nullable,
            unique=col.unique,
            options=dict(col.options),
            row_key=doc_id,
        )
        if not skip:
            column_ph[col.name] = _to_json(value)
    for custom_def in personals.custom:
        if custom_def.name in custom_ph or custom_def.name in column_ph:
            continue
        value, _ = placeholder_for(
            custom_def.field_type, nullable=custom_def.nullable, unique=False, options=None
        )
        custom_ph[custom_def.name] = _to_json(value)
    return column_ph, custom_ph


async def _scrub_audit_diffs(
    connection: EngineConnection,
    tenant_id: UUID,
    docs: dict[UUID, dict[str, Any]],
    personals: EntityPersonals,
    shown: Mapping[UUID, Mapping[str, Any]],
) -> int:
    """Replace personal old values inside ``audit.change_log`` diffs.

    ``docs`` maps EVERY in-scope document to the per-field placeholders
    actually written (empty when the row needed no UPDATE). Markers for
    untouched fields resolve deterministically per row, so unique
    per-row values scrub to their exact value and already-cleared rows
    are scrubbed too. Values of deleted custom fields go as well, also those
    older than a new field of the same name. Precise per-field scrubbing -- never a blind
    find-and-replace, so unrelated values that happen to match stay
    untouched. ``shown`` has the values of the kept records: the history of such
    a record keeps those and no others. Returns the number of audit rows rewritten.
    """
    if not docs:
        return 0
    rewritten = 0
    doc_ids = list(docs.keys())
    for start in range(0, len(doc_ids), limits.SCOPE_PAGE_ROWS):
        chunk = doc_ids[start : start + limits.SCOPE_PAGE_ROWS]
        rows = await connection.fetch(
            "SELECT id, created_at, action, document_id, diff FROM audit.change_log"
            " WHERE tenant_id = $1 AND document_id = ANY($2::uuid[])",
            tenant_id,
            chunk,
        )
        for row in rows:
            column_ph, custom_ph = _scrub_markers(
                str(row["document_id"]), personals, docs.get(row["document_id"], {})
            )
            try:
                diff = (
                    json.loads(row["diff"]) if isinstance(row["diff"], str) else dict(row["diff"])
                )
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if not isinstance(diff, dict):
                continue
            for name in _custom_names(str(row["action"]), diff):
                if not personals.owns(name, row["created_at"]):
                    custom_ph.setdefault(name, None)
            new_diff, changed = _scrub_one(
                str(row["action"]), diff, column_ph, custom_ph, shown.get(row["document_id"], {})
            )
            if changed:
                await update(
                    connection,
                    CHANGE_LOG,
                    (row["id"], row["created_at"]),
                    {"diff": json.dumps(new_diff)},
                    tenant_id=tenant_id,
                )
                rewritten += 1
    return rewritten


async def _scrub_removed_rows(
    engine: common.EngineHandle, resolved: Mapping[str, list[UUID]]
) -> int:
    """Scrub the history of rows that were taken out of the documents before the run.

    The row is gone, but the history of its document still shows what was in it.
    Returns the number of audit rows rewritten.
    """
    connection, tenant_id = engine.tx.connection, engine.tenant_id
    rewritten = 0
    for entity_key, ids in sorted(resolved.items()):
        for child_key in sorted({child for _, child in await rows.tables_of(engine, entity_key)}):
            personals = await _personals(engine, child_key)
            found = await connection.fetch(
                "SELECT DISTINCT document_id FROM audit.change_log"
                " WHERE tenant_id = $1 AND entity = $2 AND diff->>'parent_id' = ANY($3::text[])"
                " AND document_id <> ALL($4::uuid[])",
                tenant_id,
                f"{personals.schema}.{personals.table}",
                [str(item) for item in ids],
                resolved.get(child_key, []),
            )
            removed: dict[UUID, dict[str, Any]] = {row["document_id"]: {} for row in found}
            with audit_scrub():
                rewritten += await _scrub_audit_diffs(connection, tenant_id, removed, personals, {})
    return rewritten


def _custom_names(action: str, diff: dict[str, Any]) -> set[str]:
    """The names of the custom values in an audit diff."""
    node = diff.get("custom")
    if not isinstance(node, dict):
        return set()
    parts = [node.get("old"), node.get("new")] if action == "update" else [node]
    return {str(name) for part in parts if isinstance(part, dict) for name in part}


def _scrub_one(
    action: str,
    diff: dict[str, Any],
    column_ph: dict[str, Any],
    custom_ph: dict[str, Any],
    shown: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Scrub one audit diff, except the values in ``shown``; return ``(diff, changed)``."""

    def scrubbed(name: str, value: Any, placeholder: Any) -> Any:
        stays = value is not None and shown.get(name) is not None and str(shown[name]) == str(value)
        return value if stays else placeholder

    changed = False
    if action == "update":
        for fld, placeholder in column_ph.items():
            node = diff.get(fld)
            if isinstance(node, dict) and ("old" in node or "new" in node):
                clean = {
                    side: scrubbed(fld, node.get(side), placeholder) for side in ("old", "new")
                }
                if any(node.get(side) != clean[side] for side in clean):
                    diff[fld] = clean
                    changed = True
        node = diff.get("custom")
        payloads = [node.get("old"), node.get("new")] if isinstance(node, dict) else []
    else:
        for fld, placeholder in column_ph.items():
            if fld in diff and diff[fld] != (value := scrubbed(fld, diff[fld], placeholder)):
                diff[fld] = value
                changed = True
        payloads = [diff.get("custom")]
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        for key, placeholder in custom_ph.items():
            if key in payload and payload[key] != (
                value := scrubbed(key, payload[key], placeholder)
            ):
                payload[key] = value
                changed = True
    return diff, changed


async def _delete_scope_attachments(
    engine: common.EngineHandle,
    resolved: dict[str, list[UUID]],
    *,
    s3: Any = None,
    s3_settings: Any = None,
) -> tuple[list[str], list[dict[str, str]]]:
    """Delete the scope's attachment blobs and rows (explicit request only).

    Attachments are the one store the anonymization touches beyond the
    database, and only when the scope asked for it. Every object deletes
    best-effort from S3; only confirmed deletions retire their rows and
    count as deleted, failures are reported for retry. Returns
    ``(deleted_ids, failures)``.
    """
    from erp_core.storage import get_s3_client, s3_settings_from_env

    doc_ids: list[UUID] = []
    for ids in resolved.values():
        doc_ids.extend(ids)
    if not doc_ids:
        return [], []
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
        return [], []
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for row in rows:
        ok, error = await common.delete_key(s3, s3_settings.bucket, str(row["storage_key"]))
        if ok:
            deleted.append(row["id"])
        else:
            failed.append({"id": str(row["id"]), "reason": error or "delete failed"})
    if deleted:
        await update_where(
            connection,
            ATTACHMENT,
            {"status": "deleted", "deleted_at": NOW},
            {"id": In(deleted)},
            tenant_id=engine.tenant_id,
        )
    return [str(item) for item in deleted], failed
