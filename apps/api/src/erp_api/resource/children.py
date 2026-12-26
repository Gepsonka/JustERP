"""Child-table reads and writes (§6.2, issue #24)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.data import NOW, In, Increment, delete_where, insert_many, raw_write, update
from erp_core.db import EngineConnection
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import fillable_fields, granted_permlevels, writable_fields
from pydantic_core import PydanticUndefined

from erp_api.models import READABLE_STANDARD_FIELDS, WriteSpec, get_write_spec
from erp_api.resource.common import (
    CHILD_LINK_COLUMNS,
    _bind_value,
    _check_identifier,
    _json_default,
    _row_to_document,
    _split_table,
    _stored_custom,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _field_levels,
    _qualified,
    _readable_names,
    _strip_unreadable,
    entity_table,
    level0_field_names,
    shared_document_ids,
)
from erp_api.resource.errors import (
    _column_types,
    _unique_index_columns,
    check_text_values,
    coerce_column_values,
    reraise_db_error,
    validate_write_values,
)


def _require_parent_entity(bundle: CompiledRequest, entity_key: str, action: str) -> None:
    """Reject direct child writes: child rows are managed through the parent.

    Child rows are created, reordered and deleted by the parent's create and
    PATCH flows in the parent's transaction; a direct write would bypass the
    parent's lifecycle (a backdoor around submit/cancel immutability), so it
    is a 400, never a silent success. Reads and lists stay available so
    child rows are reportable through the query builder.
    """
    if bundle.entity.is_child:
        raise errors.ValidationError(
            f"Cannot {action} {entity_key} directly:"
            " child rows are managed through the parent document",
            field_errors=[
                {
                    "field": "document",
                    "message": "write the parent document instead; child rows are saved with it",
                }
            ],
        )


async def _child_request(engine: EngineHandle, child_key: str) -> CompiledRequest:
    """Load the compiled request bundle for a ``table`` field's child entity."""
    try:
        compiled, etag = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=child_key
        )
    except errors.NotFound:
        raise errors.IntegrationError(f"Unknown child entity {child_key!r}") from None
    if not compiled.is_child:
        raise errors.IntegrationError(
            f"Entity {child_key!r} is not a child entity: table fields must target child entities"
        )
    spec = get_write_spec(str(engine.tenant_id), child_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    return CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)


async def _not_null_columns(engine: EngineHandle, bundle: CompiledRequest) -> set[str]:
    """The columns of a child table that cannot be empty."""
    rows = await engine.tx.connection.fetch(
        "SELECT a.attname FROM pg_attribute a"
        " JOIN pg_class t ON t.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = t.relnamespace"
        " WHERE n.nspname = $1 AND t.relname = $2"
        " AND a.attnum > 0 AND NOT a.attisdropped AND a.attnotnull",
        bundle.schema,
        bundle.table,
    )
    return {str(row["attname"]) for row in rows}


def _cleared_cells(
    body: dict[str, Any], *, spec: WriteSpec, not_null: set[str]
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """What the ``null`` cells of a row store, and a problem per cell that needs a value.

    ``null`` empties a cell. A column that cannot be empty goes back to the
    default of its field instead, and is refused when it has none.
    """
    cleared: dict[str, Any] = {}
    problems: list[dict[str, str]] = []
    for name in sorted(key for key in spec.writable if key in body and body[key] is None):
        if name not in spec.required and name not in not_null:
            cleared[name] = None
            continue
        default = spec.model.model_fields[name].default if name not in spec.required else None
        if default is None or default is PydanticUndefined:
            problems.append({"field": name, "code": "required", "message": "must not be empty"})
        else:
            cleared[name] = default
    return cleared, problems


def _validate_child_rows(
    entity_key: str,
    field_name: str,
    *,
    child_key: str,
    child_spec: WriteSpec,
    writable: set[str],
    known: set[str],
    not_null: set[str],
    rows: Any,
    partial: bool,
) -> list[tuple[UUID | None, dict[str, Any]]]:
    """Validate raw child rows against the child entity's write model.

    Returns ``(row_id, values)`` pairs: ``row_id`` is set only on PATCH for
    rows that match a stored row, ``None`` for rows to insert. New rows on
    create carrying an ``id`` are rejected (ids are engine-assigned).

    Rows may echo back what a read returned: ``id`` is the row identity
    and the link columns plus standard columns are engine-managed, so they
    are stripped before validation and ``idx`` is recomputed from the
    incoming position. An empty cell comes back as ``null``, which also
    clears one (:func:`_cleared_cells`). Anything else unknown or
    unwritable is 400.
    """
    if not isinstance(rows, list):
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len([field_name])} field problem(s)",
            field_errors=[{"field": field_name, "message": "table field must be a list of rows"}],
        )
    validated: list[tuple[UUID | None, dict[str, Any]]] = []
    for index, raw in enumerate(rows):
        where = f"{field_name}[{index}]"
        if not isinstance(raw, dict):
            raise errors.ValidationError(
                f"Invalid {entity_key} document: 1 field problem(s)",
                field_errors=[{"field": where, "message": "child row must be a mapping"}],
            )
        row_id: UUID | None = None
        if raw.get("id") is not None:
            try:
                row_id = UUID(str(raw["id"]))
            except ValueError:
                raise errors.ValidationError(
                    f"Invalid {entity_key} document: 1 field problem(s)",
                    field_errors=[
                        {"field": f"{where}.id", "message": "child row id must be a UUID"}
                    ],
                ) from None
            if not partial:
                raise errors.ValidationError(
                    f"Invalid {entity_key} document: 1 field problem(s)",
                    field_errors=[
                        {
                            "field": f"{where}.id",
                            "message": "child row ids are assigned by the engine",
                        }
                    ],
                )
        body = {
            key: value
            for key, value in raw.items()
            if key != "id" and key not in CHILD_LINK_COLUMNS and key not in READABLE_STANDARD_FIELDS
        }
        denied = sorted(key for key in body if key in known and key not in writable)
        unknown = sorted(key for key in body if key not in writable and key not in known)
        problems = [
            {"field": f"{where}.{key}", "message": f"unknown field {key!r}"} for key in unknown
        ]
        problems += [
            {"field": f"{where}.{key}", "message": f"field {key!r} is not writable"}
            for key in denied
        ]
        if not problems:
            cleared, empty = _cleared_cells(body, spec=child_spec, not_null=not_null)
            problems = [{**problem, "field": f"{where}.{problem['field']}"} for problem in empty]
        if problems:
            raise errors.ValidationError(
                f"Invalid {entity_key} document: {len(problems)} field problem(s)",
                field_errors=problems,
            )
        try:
            validated_row = validate_write_values(
                child_key,
                child_spec,
                {key: value for key, value in body.items() if key not in cleared}
                | {key: value for key, value in cleared.items() if value is not None},
                partial=partial,
            )
        except errors.ValidationError as exc:
            raise errors.ValidationError(
                f"Invalid {entity_key} document: {len(exc.field_errors)} field problem(s)",
                field_errors=[
                    {
                        "field": f"{where}.{error.get('field', '?')}",
                        "message": error.get("message", ""),
                    }
                    for error in exc.field_errors
                ],
            ) from exc
        validated_row |= {key: None for key, value in cleared.items() if value is None}
        validated.append((row_id, validated_row))
    return validated


async def _prepare_child_rows(
    engine: EngineHandle,
    *,
    entity_key: str,
    parent_spec: WriteSpec,
    raw: dict[str, Any],
    partial: bool,
    shared: bool = False,
) -> dict[str, tuple[CompiledRequest, list[tuple[UUID | None, dict[str, Any]]]]]:
    """Validate incoming ``table`` payloads against each child entity (§7.2).

    Returns ``field name -> (child bundle, validated rows)`` for every
    table field present in the payload. Row columns keep the child
    entity's own permlevels: a row column the caller cannot write is 400,
    same as writing it through the parent field. ``shared`` says that a share
    lets the caller write this document: its rows' base fields come with it.
    """
    prepared: dict[str, tuple[CompiledRequest, list[tuple[UUID | None, dict[str, Any]]]]] = {}
    for field_name, child_key in parent_spec.child_targets.items():
        if field_name not in raw:
            continue
        child_bundle = await _child_request(engine, child_key)
        child_grants = await _bundle_for(engine, child_key)
        child_levels = _field_levels(child_bundle.entity)
        # A new document brings its rows with it; stored rows need the right to change them.
        open_fields = writable_fields if partial else fillable_fields
        child_writable = set(
            open_fields(child_grants, roles=engine.roles, entity_key=child_key, fields=child_levels)
        )
        if shared:
            child_writable |= level0_field_names(child_bundle.entity)
        incoming = raw[field_name]
        has_nulls = isinstance(incoming, list) and any(
            isinstance(row, dict) and None in row.values() for row in incoming
        )
        rows = _validate_child_rows(
            entity_key,
            field_name,
            child_key=child_key,
            child_spec=child_bundle.spec,
            writable=child_writable,
            known={name for name, _ in child_levels},
            not_null=await _not_null_columns(engine, child_bundle) if has_nulls else set(),
            rows=incoming,
            partial=partial,
        )
        prepared[field_name] = (child_bundle, rows)
    return prepared


async def _load_child_rows(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    bundle: CompiledRequest,
    parent_id: UUID,
    parent_field: str,
) -> list[Any]:
    """Load stored child rows for one parent field, in ``idx`` order (§6.2)."""
    names = [
        "custom",
        *(name for name in READABLE_STANDARD_FIELDS if name != "deleted_at"),
        *bundle.spec.column_fields,
        *CHILD_LINK_COLUMNS,
    ]
    select_list = ", ".join(
        f'"{_check_identifier("column", name)}"' for name in dict.fromkeys(names)
    )
    rows: list[Any] = await connection.fetch(
        f"SELECT {select_list} FROM {_qualified(bundle)}"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = $3"
        ' AND deleted_at IS NULL ORDER BY "idx" ASC, "id" ASC',
        tenant_id,
        parent_id,
        parent_field,
    )
    return rows


async def _attach_child_tables(
    engine: EngineHandle,
    bundle: CompiledRequest,
    document: dict[str, Any],
    *,
    readable: set[str],
) -> dict[str, Any]:
    """Embed child tables into a parent document, ordered by ``idx`` (§12)."""
    targets = bundle.spec.child_targets
    if not targets:
        return document
    parent_id = UUID(str(document["id"]))
    shared = str(parent_id) in await shared_document_ids(engine, entity_key=bundle.entity.key)
    for field_name, child_key in targets.items():
        if field_name not in readable:
            continue
        child_bundle = await _child_request(engine, child_key)
        stored = await _load_child_rows(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            bundle=child_bundle,
            parent_id=parent_id,
            parent_field=field_name,
        )
        grants = await _bundle_for(engine, child_key)
        child_readable = _readable_names(
            grants,
            engine=engine,
            entity_key=child_key,
            spec=child_bundle.spec,
            compiled=child_bundle.entity,
        ) | set(CHILD_LINK_COLUMNS)
        if shared:  # A share shows the base fields of the rows as well.
            child_readable |= level0_field_names(child_bundle.entity)
        document[field_name] = [
            _strip_unreadable(_row_to_document(item), readable=child_readable) for item in stored
        ]
    return document


async def _insert_child_rows(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    parent_id: UUID,
    parent_field: str,
    rows: list[tuple[UUID | None, dict[str, Any]]],
    start_idx: int = 0,
) -> None:
    """Insert validated child rows with dense ``idx`` ordering (§6.2)."""
    spec = bundle.spec
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, bundle.schema, bundle.table)
    column_types = await _column_types(
        engine.tx.connection, bundle.schema, bundle.table, etag=bundle.etag
    )
    pending: list[dict[str, Any]] = []
    for offset, (_, values) in enumerate(rows):
        columns, custom = spec.split_storage(values)
        # Child rows skip hooks, but range/encoding limits still need
        # field-named 400s instead of the ``DataError`` net (issue #277).
        columns = coerce_column_values(bundle.entity.key, spec, columns, column_types=column_types)
        check_text_values(bundle.entity.key, custom)
        row: dict[str, Any] = {
            "parent_id": parent_id,
            "parent_field": parent_field,
            "idx": start_idx + offset,
            "owner_id": engine.user_id,
            "created_by": engine.user_id,
            "modified_by": engine.user_id,
        }
        for name in spec.column_fields:
            if name in columns:
                row[name] = _bind_value(columns[name])
        row["custom"] = json.dumps(custom, default=_json_default)
        pending.append(row)
    try:
        await insert_many(engine.tx.connection, entity_table(bundle), pending)
    except asyncpg.PostgresError as exc:
        reraise_db_error(
            bundle.entity.key, exc, unique_columns=unique_columns, field_names=field_names
        )


async def _delete_child_rows(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    parent_id: UUID,
    parent_field: str | None = None,
) -> None:
    """Delete child rows of one parent (one field, or every table field)."""
    where: dict[str, Any] = {"parent_id": parent_id, "deleted_at": None}
    if parent_field is not None:
        where["parent_field"] = parent_field
    await delete_where(engine.tx.connection, entity_table(bundle), where)


async def _save_child_diff(
    engine: EngineHandle,
    *,
    entity_key: str,
    field_name: str,
    child_bundle: CompiledRequest,
    parent_id: UUID,
    incoming: list[tuple[UUID | None, dict[str, Any]]],
    shared: bool,
) -> None:
    """Apply a diff-based child save in the parent's transaction (§11).

    Rows carrying a stored id are updated in place (values not sent stay as
    they are, custom fields included), rows without an id are inserted, and
    stored rows missing from the incoming list are deleted.
    The incoming order sets ``idx``, so a reorder is just a PATCH that
    resends the rows in the new order. Unknown ids are 400 (they cannot
    belong to another parent's field, so this is never a hijack).

    Adding, removing and reordering rows needs ``write`` on the child type,
    like editing them, or a share for writing the document (``shared``).
    """
    spec = child_bundle.spec
    current = await _load_child_rows(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        bundle=child_bundle,
        parent_id=parent_id,
        parent_field=field_name,
    )
    stored_rows = {row["id"]: row for row in current}
    if not shared and [row_id for row_id, _ in incoming] != list(stored_rows):
        # Nothing in a row is writable without this right, so neither is the list of them.
        child_key = child_bundle.entity.key
        grants = await _bundle_for(engine, child_key)
        if 0 not in granted_permlevels(
            grants, roles=engine.roles, entity_key=child_key, right="write"
        ):
            raise errors.ValidationError(
                f"Invalid {entity_key} document: 1 field problem(s)",
                field_errors=[
                    {"field": field_name, "message": f"rows of {field_name!r} are not writable"}
                ],
            )
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(
        engine.tx.connection, child_bundle.schema, child_bundle.table
    )
    child_column_types = await _column_types(
        engine.tx.connection, child_bundle.schema, child_bundle.table, etag=child_bundle.etag
    )
    table = entity_table(child_bundle)
    try:
        seen: set[UUID] = set()
        for index, (row_id, values) in enumerate(incoming):
            columns, custom = spec.split_storage(values)
            # Child diffs carry only changed fields; range/encoding limits
            # still need field-named 400s (issue #277).
            columns = coerce_column_values(
                child_bundle.entity.key, spec, columns, column_types=child_column_types
            )
            check_text_values(child_bundle.entity.key, custom)
            if row_id is None:
                await _insert_child_rows(
                    engine,
                    bundle=child_bundle,
                    parent_id=parent_id,
                    parent_field=field_name,
                    rows=[(None, values)],
                    start_idx=index,
                )
                continue
            if row_id not in stored_rows:
                raise errors.ValidationError(
                    f"Invalid {entity_key} document: 1 field problem(s)",
                    field_errors=[
                        {
                            "field": f"{field_name}[{index}].id",
                            "message": f"unknown {child_bundle.entity.key} row {row_id}",
                        }
                    ],
                )
            seen.add(row_id)
            changes: dict[str, Any] = {
                name: _bind_value(columns[name]) for name in spec.column_fields if name in columns
            }
            changes.update(
                custom=json.dumps(
                    {**_stored_custom(stored_rows[row_id]), **custom},
                    default=_json_default,
                ),
                idx=index,
                modified_by=engine.user_id,
                modified_at=NOW,
                version=Increment(1),
            )
            await update(engine.tx.connection, table, row_id, changes, where={"deleted_at": None})
        removed = [stored_id for stored_id in stored_rows if stored_id not in seen]
        if removed:
            await delete_where(engine.tx.connection, table, {"id": In(removed), "deleted_at": None})
    except asyncpg.PostgresError as exc:
        reraise_db_error(
            child_bundle.entity.key, exc, unique_columns=unique_columns, field_names=field_names
        )


async def _has_child_rows(
    engine: EngineHandle,
    *,
    child_bundle: CompiledRequest,
    parent_id: UUID,
    parent_field: str,
) -> bool:
    """Whether :func:`_copy_child_rows` has any row to copy."""
    found = await engine.tx.connection.fetchval(
        f"SELECT 1 FROM {_qualified(child_bundle)}"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = $3"
        " AND deleted_at IS NULL LIMIT 1",
        engine.tenant_id,
        parent_id,
        parent_field,
    )
    return found is not None


async def _copy_child_rows(
    engine: EngineHandle,
    *,
    child_bundle: CompiledRequest,
    source_parent_id: UUID,
    target_parent_id: UUID,
    parent_field: str,
) -> None:
    """Copy child rows to an amended draft (``NAME-1`` owns its own rows).

    Amendments duplicate the document: the copy gets fresh row identities
    under the new parent id with the same field, order, values and custom
    payload, so editing the amendment never touches the cancelled original.
    """
    spec = child_bundle.spec
    stored = [f'"{_check_identifier("column", name)}"' for name in spec.column_fields]
    extra = f", {', '.join(stored)}" if stored else ""
    await raw_write(
        engine.tx.connection,
        entity_table(child_bundle),
        f"INSERT INTO {_qualified(child_bundle)}"
        f" (tenant_id, parent_id, parent_field, idx, owner_id, created_by, modified_by{extra},"
        ' "custom")'
        f" SELECT tenant_id, $1, parent_field, idx, owner_id, created_by, modified_by{extra},"
        ' "custom"'
        f" FROM {_qualified(child_bundle)}"
        " WHERE tenant_id = $2 AND parent_id = $3 AND parent_field = $4"
        " AND deleted_at IS NULL RETURNING *",
        target_parent_id,
        engine.tenant_id,
        source_parent_id,
        parent_field,
        op="insert",
    )
