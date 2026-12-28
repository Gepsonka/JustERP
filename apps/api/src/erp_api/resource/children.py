"""Child-table reads and writes (§6.2, issue #24)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.custom_values import fitting_values
from erp_core.data import NOW, In, Increment, delete_where, insert_many, raw_write, update
from erp_core.db import EngineConnection
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import granted_permlevels

from erp_api.models import READABLE_STANDARD_FIELDS, WriteSpec, get_write_spec
from erp_api.resource.common import (
    CHILD_LINK_COLUMNS,
    _bind_value,
    _check_identifier,
    _custom_changes,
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
    row_writable_names,
    shared_document_ids,
)
from erp_api.resource.emptying import (
    emptied_fields,
    empty_values,
    refuse_empty,
    still_empty,
)
from erp_api.resource.errors import (
    _column_types,
    _unique_index_columns,
    check_custom_values,
    coerce_column_values,
    reraise_db_error,
    validate_write_values,
)
from erp_api.resource.gone import drop_gone_link_defaults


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


def _validate_cells(
    entity_key: str,
    child_key: str,
    child_spec: WriteSpec,
    body: dict[str, Any],
    *,
    where: str,
    partial: bool,
) -> dict[str, Any]:
    """The values of the row ``where``; rows have no hooks that could fill an emptied cell."""
    try:
        emptied = emptied_fields(child_spec, body)
        empty = empty_values(child_spec, emptied)
        values = validate_write_values(
            child_key,
            child_spec,
            body,
            partial=partial,
            needs_value=frozenset(still_empty(child_spec, empty, emptied)),
        )
        values |= empty
        if not partial:
            refuse_empty(child_spec, still_empty(child_spec, values, child_spec.writable))
    except errors.UnprocessableError as exc:
        for problem in exc.field_errors:
            problem["field"] = f"{where}.{problem['field']}"
        raise
    except errors.ValidationError as exc:
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(exc.field_errors)} field problem(s)",
            field_errors=[
                {**error, "field": f"{where}.{error.get('field', '?')}"}
                for error in exc.field_errors
            ],
        ) from exc
    return values


def _validate_child_rows(
    entity_key: str,
    field_name: str,
    *,
    child_key: str,
    child_spec: WriteSpec,
    writable: set[str],
    known: set[str],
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
    empties one (:mod:`erp_api.resource.emptying`). Anything else unknown or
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
        if problems:
            raise errors.ValidationError(
                f"Invalid {entity_key} document: {len(problems)} field problem(s)",
                field_errors=problems,
            )
        validated_row = _validate_cells(
            entity_key,
            child_key,
            child_spec,
            body,
            where=where,
            # A row the update adds is as new as one of a new document.
            partial=row_id is not None,
        )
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
    ``null`` for the table itself empties it, like a list without rows.
    """
    prepared: dict[str, tuple[CompiledRequest, list[tuple[UUID | None, dict[str, Any]]]]] = {}
    for field_name, child_key in parent_spec.child_targets.items():
        if field_name not in raw:
            continue
        child_bundle = await _child_request(engine, child_key)
        child_grants = await _bundle_for(engine, child_key)
        child_levels = _field_levels(child_bundle.entity)
        # Where an account may create a document, it may write the rows that come with it.
        child_writable = row_writable_names(
            child_bundle.entity, child_grants, roles=engine.roles, shared=shared
        )
        incoming = raw[field_name]
        if incoming is None:
            refuse_empty(parent_spec, {field_name} & parent_spec.required)
            incoming = []
        rows = _validate_child_rows(
            entity_key,
            field_name,
            child_key=child_key,
            child_spec=child_bundle.spec,
            writable=child_writable,
            known={name for name, _ in child_levels},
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
    parent_ids: Sequence[UUID],
    parent_field: str,
) -> list[Any]:
    """Load stored child rows of one table field, those of each parent in ``idx`` order (§6.2)."""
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
        " WHERE tenant_id = $1 AND parent_id = ANY($2::uuid[]) AND parent_field = $3"
        ' AND deleted_at IS NULL ORDER BY "idx" ASC, "id" ASC',
        tenant_id,
        list(parent_ids),
        parent_field,
    )
    return rows


async def _count_child_rows(
    engine: EngineHandle,
    bundle: CompiledRequest,
    document_ids: Sequence[str],
    *,
    readable: Mapping[str, set[str]],
) -> Counter[str]:
    """How many table rows :func:`_attach_child_tables` would embed into each document."""
    counts: Counter[str] = Counter()
    for field_name, child_key in bundle.spec.child_targets.items():
        parents = [UUID(item) for item in document_ids if field_name in readable[item]]
        if not parents:
            continue
        child_bundle = await _child_request(engine, child_key)
        for row in await engine.tx.connection.fetch(
            f"SELECT parent_id, count(*) AS n FROM {_qualified(child_bundle)}"
            " WHERE tenant_id = $1 AND parent_id = ANY($2::uuid[]) AND parent_field = $3"
            " AND deleted_at IS NULL GROUP BY parent_id",
            engine.tenant_id,
            parents,
            field_name,
        ):
            counts[str(row["parent_id"])] += row["n"]
    return counts


async def _readable_row_names(
    engine: EngineHandle, bundle: CompiledRequest, *, shared: bool
) -> set[str]:
    """What the caller reads of the rows of one child type."""
    grants = await _bundle_for(engine, bundle.entity.key)
    names = _readable_names(
        grants,
        engine=engine,
        entity_key=bundle.entity.key,
        spec=bundle.spec,
        compiled=bundle.entity,
    ) | set(CHILD_LINK_COLUMNS)
    if shared:  # A share shows the base fields of the rows as well.
        names |= level0_field_names(bundle.entity)
    return names


async def _attach_child_tables(
    engine: EngineHandle,
    bundle: CompiledRequest,
    documents: Sequence[dict[str, Any]],
    *,
    readable: Mapping[str, set[str]],
) -> None:
    """Embed the child tables into parent documents, ordered by ``idx`` (§12).

    ``readable`` has the fields the caller sees of each document, by its id: a
    share may open more of one than of the next.
    """
    targets = bundle.spec.child_targets
    if not targets or not documents:
        return
    shared_ids = await shared_document_ids(engine, entity_key=bundle.entity.key)
    for field_name, child_key in targets.items():
        parents = {
            str(document["id"]): document
            for document in documents
            if field_name in readable[str(document["id"])]
        }
        if not parents:
            continue
        child_bundle = await _child_request(engine, child_key)
        stored = await _load_child_rows(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            bundle=child_bundle,
            parent_ids=[UUID(parent_id) for parent_id in parents],
            parent_field=field_name,
        )
        names = {
            shared: await _readable_row_names(engine, child_bundle, shared=shared)
            for shared in {parent_id in shared_ids for parent_id in parents}
        }
        for document in parents.values():
            document[field_name] = []
        for row in stored:
            parent_id = str(row["parent_id"])
            parents[parent_id][field_name].append(
                _strip_unreadable(
                    _row_to_document(row, child_bundle.spec),
                    readable=names[parent_id in shared_ids],
                )
            )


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
    unique_columns = await _unique_index_columns(engine.tx.connection, bundle)
    column_types = await _column_types(
        engine.tx.connection, bundle.schema, bundle.table, etag=bundle.etag
    )
    fixed = dict(spec.fixed_defaults)
    await drop_gone_link_defaults(engine, bundle.entity, [fixed])
    pending: list[dict[str, Any]] = []
    for offset, (_, values) in enumerate(rows):
        columns, custom = spec.split_storage(values)
        custom = fixed | custom
        # Child rows skip hooks, but range/encoding limits still need
        # field-named 400s instead of the ``DataError`` net (issue #277).
        columns = coerce_column_values(bundle.entity.key, spec, columns, column_types=column_types)
        check_custom_values(bundle.entity.key, spec, custom)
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
        parent_ids=[parent_id],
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
    unique_columns = await _unique_index_columns(engine.tx.connection, child_bundle)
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
            check_custom_values(child_bundle.entity.key, spec, custom)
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
                **_custom_changes(
                    custom, fitting_values(_stored_custom(stored_rows[row_id]), spec.field_types)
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
    if child_bundle.entity.source is not None:
        rows = await _load_child_rows(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            bundle=child_bundle,
            parent_ids=[source_parent_id],
            parent_field=parent_field,
        )
        kept = ("parent_field", "idx", "owner_id", "created_by", "modified_by", "custom")
        await insert_many(
            engine.tx.connection,
            entity_table(child_bundle),
            [{"parent_id": target_parent_id, **{name: row[name] for name in kept}} for row in rows],
        )
        return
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
