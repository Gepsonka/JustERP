"""Lifecycle actions: submit / cancel / amend + delete (§11)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.hooks import HookEvent
from erp_core.metadata.compiler import get_compiled_entity

from erp_api.models import READABLE_STANDARD_FIELDS, get_write_spec
from erp_api.resource.children import (
    _child_request,
    _copy_child_rows,
    _delete_child_rows,
    _require_parent_entity,
)
from erp_api.resource.common import (
    _bind_value,
    _check_entity_key,
    _check_identifier,
    _json_default,
    _row_to_document,
    _split_table,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    EngineHandle,
    _build_controller,
    _bundle_for,
    _ensure_any_grant,
    _flush_hook_side_effects,
    _qualified,
    _record_clause,
    reject_ledger_write,
)
from erp_api.resource.errors import _unique_index_columns, reraise_db_error, validate_write_values
from erp_api.resource.read import read_document
from erp_api.resource.write import RequestHookContext

# ---------------------------------------------------------------------------
# Lifecycle actions: submit / cancel / amend + delete (§11)
# ---------------------------------------------------------------------------

#: Action name -> the right the caller must hold (checked owner-blind;
#: row visibility still reads as 404 through the read record clause).
_ACTION_RIGHTS: dict[str, tuple[str, ...]] = {
    "submit": ("submit", "read"),
    "cancel": ("cancel", "read"),
    "amend": ("create", "read"),
}


_ACTION_EVENTS: dict[str, tuple[str, int]] = {
    "submit": ("submitted", 1),
    "cancel": ("cancelled", 2),
}


_AMEND_NAME_ATTEMPTS: int = 100


def _require_action_version(body: dict[str, Any], *, entity_key: str, action: str) -> int:
    """Extract the optimistic-locking version action bodies must carry."""
    if "version" not in body:
        raise errors.ValidationError(
            f"{action} {entity_key} requires the current 'version'",
            field_errors=[{"field": "version", "message": "this field is required"}],
        )
    expected = body["version"]
    if isinstance(expected, bool) or not isinstance(expected, int):
        raise errors.ValidationError(
            f"{action} {entity_key} needs an integer 'version'",
            field_errors=[{"field": "version", "message": "must be an integer"}],
        )
    return expected


async def _load_for_action(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    *,
    rights: tuple[str, ...],
    action: str,
) -> tuple[CompiledRequest, dict[str, Any]]:
    """Grant gate (403 owner-blind, naming entity and right) + hidden-row fetch.

    The first listed right is the action right; every right is enforced
    through :func:`_ensure_any_grant`, then the row loads under the read
    record clause so foreign or hidden rows read as 404, never 403.
    """
    _check_entity_key(entity_key)
    try:
        compiled, etag = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
    except errors.NotFound:
        raise errors.NotFound(f"Unknown entity {entity_key!r}") from None
    grants = await _bundle_for(engine, entity_key)
    for right in rights:
        await _ensure_any_grant(
            grants, engine=engine, entity_key=entity_key, right=right, document_id=document_id
        )
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    reject_ledger_write(entity_key, compiled, action=action)
    _require_parent_entity(bundle, entity_key, action)
    clause, extra = await _record_clause(engine, grants, spec, entity_key, "read", offset=2)
    columns = [
        "custom",
        *(name for name in READABLE_STANDARD_FIELDS if name != "deleted_at"),
        *spec.column_fields,
    ]
    select_list = ", ".join(
        f'"{_check_identifier("column", name)}"' for name in dict.fromkeys(columns)
    )
    query = (
        f"SELECT {select_list} FROM {_qualified(bundle)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    params: list[Any] = [document_id, engine.tenant_id, *extra]
    if clause is not None:
        query += f" AND {clause}"
    row = await engine.tx.connection.fetchrow(query, *params)
    if row is None:
        raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
    return bundle, _row_to_document(row)


async def _transition_docstatus(
    engine: EngineHandle,
    bundle: CompiledRequest,
    entity_key: str,
    document_id: UUID,
    *,
    action: str,
    event: str,
    docstatus: int,
    expected: int,
    hook_events: tuple[HookEvent, HookEvent],
) -> dict[str, Any]:
    """Apply a submit/cancel transition with hooks, trigger guard and outbox."""
    doc = {"docstatus": docstatus}
    ctx = RequestHookContext(
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        engine=engine,
        document_id=document_id,
    )
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, hook_events[0], doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, hook_events[1], doc, ctx, controller=controller)
    field_names = set(bundle.spec.writable) | set(bundle.spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, bundle.schema, bundle.table)
    try:
        updated = await engine.tx.connection.fetchrow(
            f"UPDATE {_qualified(bundle)}"
            " SET docstatus = $1, modified_by = $2, modified_at = now(),"
            ' "version" = "version" + 1'
            " WHERE id = $3 AND tenant_id = $4 AND version = $5 AND deleted_at IS NULL"
            " RETURNING version",
            docstatus,
            engine.user_id,
            document_id,
            engine.tenant_id,
            expected,
        )
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    if updated is None:
        reread = await engine.tx.connection.fetchrow(
            f"SELECT version FROM {_qualified(bundle)}"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            engine.tenant_id,
        )
        if reread is None:
            raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
        conflict = errors.ConflictError(
            f"{entity_key} document was modified concurrently"
            f" (current version: {reread['version']})"
        )
        conflict.details["current_version"] = int(reread["version"])
        raise conflict
    if ctx.document_id is None:
        ctx.document_id = document_id
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action=action,
        changed={"docstatus": docstatus},
        docstatus=docstatus,
    )
    return await read_document(engine, entity_key, document_id)


async def submit_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any]:
    """Submit a draft: docstatus 0 -> 1, then immutable except allow_on_submit."""
    expected = _require_action_version(body, entity_key=entity_key, action="submit")
    bundle, current = await _load_for_action(
        engine, entity_key, document_id, rights=_ACTION_RIGHTS["submit"], action="submit"
    )
    if not bundle.entity.is_submittable:
        raise errors.ValidationError(
            f"{entity_key} is not submittable in v0",
            field_errors=[{"field": "docstatus", "message": "entity is not submittable"}],
        )
    if int(current["docstatus"]) != 0:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is already submitted or cancelled",
            field_errors=[{"field": "docstatus", "message": "only drafts can be submitted"}],
        )
    if int(current["version"]) != expected:
        conflict = errors.ConflictError(
            f"{entity_key} {current['name']} was modified concurrently"
            f" (current version: {current['version']})"
        )
        conflict.details["current_version"] = int(current["version"])
        raise conflict
    return await _transition_docstatus(
        engine,
        bundle,
        entity_key,
        document_id,
        action="submit",
        event=_ACTION_EVENTS["submit"][0],
        docstatus=_ACTION_EVENTS["submit"][1],
        expected=expected,
        hook_events=("before_submit", "on_submit"),
    )


async def cancel_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any]:
    """Cancel a submitted document: docstatus 1 -> 2 with reversing hooks."""
    expected = _require_action_version(body, entity_key=entity_key, action="cancel")
    bundle, current = await _load_for_action(
        engine, entity_key, document_id, rights=_ACTION_RIGHTS["cancel"], action="cancel"
    )
    if not bundle.entity.is_submittable:
        raise errors.ValidationError(
            f"{entity_key} is not submittable in v0",
            field_errors=[{"field": "docstatus", "message": "entity is not submittable"}],
        )
    if int(current["docstatus"]) != 1:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is not submitted",
            field_errors=[
                {"field": "docstatus", "message": "only submitted documents can be cancelled"}
            ],
        )
    if int(current["version"]) != expected:
        conflict = errors.ConflictError(
            f"{entity_key} {current['name']} was modified concurrently"
            f" (current version: {current['version']})"
        )
        conflict.details["current_version"] = int(current["version"])
        raise conflict
    return await _transition_docstatus(
        engine,
        bundle,
        entity_key,
        document_id,
        action="cancel",
        event=_ACTION_EVENTS["cancel"][0],
        docstatus=_ACTION_EVENTS["cancel"][1],
        expected=expected,
        hook_events=("before_cancel", "on_cancel"),
    )


async def amend_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any]:
    """Amend a cancelled document: copy it into a new NAME-1 draft.

    The amendment is a creation (needs the ``create`` right on top of
    ``read``), named ``<original>-<n>`` so the link to the cancelled
    original stays derivable; the outbox payload records ``amended_from``.
    """
    expected = _require_action_version(body, entity_key=entity_key, action="amend")
    bundle, current = await _load_for_action(
        engine, entity_key, document_id, rights=_ACTION_RIGHTS["amend"], action="amend"
    )
    if not bundle.entity.is_submittable:
        raise errors.ValidationError(
            f"{entity_key} is not submittable in v0",
            field_errors=[{"field": "docstatus", "message": "entity is not submittable"}],
        )
    if int(current["docstatus"]) != 2:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is not cancelled",
            field_errors=[
                {"field": "docstatus", "message": "only cancelled documents can be amended"}
            ],
        )
    if int(current["version"]) != expected:
        conflict = errors.ConflictError(
            f"{entity_key} {current['name']} was modified concurrently"
            f" (current version: {current['version']})"
        )
        conflict.details["current_version"] = int(current["version"])
        raise conflict
    spec = bundle.spec
    # Stored NULLs never validate: the write model has no nullable fields
    # in v0, so explicit nulls are rejected on create too. Amend mirrors
    # create by copying only the values the document actually holds.
    source = {
        key: current[key] for key in spec.writable if key in current and current[key] is not None
    }
    validated = validate_write_values(entity_key, spec, source)
    columns, custom = spec.split_storage(validated)
    base_name = str(current["name"])
    amended_name: str | None = None
    for attempt in range(1, _AMEND_NAME_ATTEMPTS + 1):
        candidate = f"{base_name}-{attempt}"
        taken = await engine.tx.connection.fetchval(
            f"SELECT 1 FROM {_qualified(bundle)} WHERE tenant_id = $1 AND name = $2",
            engine.tenant_id,
            candidate,
        )
        if taken is None:
            amended_name = candidate
            break
    if amended_name is None:
        raise errors.ConflictError(
            f"{entity_key} {base_name} has no free amendment name ({_AMEND_NAME_ATTEMPTS} attempts)"
        )
    doc: dict[str, Any] = {"docstatus": 0, **columns, **custom}
    ctx = RequestHookContext(tenant_id=engine.tenant_id, user_id=engine.user_id, engine=engine)
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, "before_validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "before_insert", doc, ctx, controller=controller)
    stored_columns, stored_custom = spec.split_storage(
        {key: value for key, value in doc.items() if key in spec.writable}
    )
    insert_columns = ["tenant_id", "name", "owner_id", "created_by", "modified_by"]
    insert_values: list[Any] = [
        engine.tenant_id,
        amended_name,
        engine.user_id,
        engine.user_id,
        engine.user_id,
    ]
    for name in spec.column_fields:
        if name in stored_columns:
            insert_columns.append(name)
            insert_values.append(_bind_value(stored_columns[name]))
    insert_columns.append("custom")
    insert_values.append(json.dumps(stored_custom, default=_json_default))
    placeholders = ", ".join(f"${index}" for index in range(1, len(insert_columns) + 1))
    quoted = ", ".join(f'"{_check_identifier("column", name)}"' for name in insert_columns)
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, bundle.schema, bundle.table)
    try:
        row = await engine.tx.connection.fetchrow(
            f"INSERT INTO {_qualified(bundle)} ({quoted}) VALUES ({placeholders})"
            " RETURNING id, version",
            *insert_values,
        )
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    assert row is not None
    amended_id = UUID(str(row["id"]))
    # The amendment owns its own rows: copy each table field so editing
    # the draft never touches the cancelled original's children.
    for field_name, child_key in spec.child_targets.items():
        child_bundle = await _child_request(engine, child_key)
        await _copy_child_rows(
            engine,
            child_bundle=child_bundle,
            source_parent_id=document_id,
            target_parent_id=amended_id,
            parent_field=field_name,
        )
    await hooks.dispatch(entity_key, "after_insert", doc, ctx, controller=controller)
    if ctx.document_id is None:
        ctx.document_id = amended_id
    changed = {key: value for key, value in doc.items() if key in spec.writable or key == "name"}
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=amended_id,
        action="amended",
        changed=changed,
        extra={
            "amended_from": {"id": str(document_id), "name": base_name},
        },
    )
    return await read_document(engine, entity_key, amended_id)


async def delete_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any] | None:
    """Delete a draft outright; soft-delete a cancelled document.

    Submitted documents must be cancelled first (400). Returns ``None``
    for a hard delete (the route answers 204) and the stamped document
    for a soft delete.
    """
    expected = _require_action_version(body, entity_key=entity_key, action="delete")
    bundle, current = await _load_for_action(
        engine, entity_key, document_id, rights=("delete", "read"), action="delete"
    )
    if int(current["version"]) != expected:
        conflict = errors.ConflictError(
            f"{entity_key} {current['name']} was modified concurrently"
            f" (current version: {current['version']})"
        )
        conflict.details["current_version"] = int(current["version"])
        raise conflict
    status = int(current["docstatus"])
    if status == 1:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is submitted: cancel it before deleting",
            field_errors=[
                {"field": "docstatus", "message": "submitted documents cannot be deleted"}
            ],
        )
    if status == 0:
        for _, child_key in bundle.spec.child_targets.items():
            child_bundle = await _child_request(engine, child_key)
            await _delete_child_rows(engine, bundle=child_bundle, parent_id=document_id)
        deleted = await engine.tx.connection.fetchrow(
            f"DELETE FROM {_qualified(bundle)}"
            " WHERE id = $1 AND tenant_id = $2 AND version = $3 AND deleted_at IS NULL"
            " RETURNING id",
            document_id,
            engine.tenant_id,
            expected,
        )
        if deleted is None:
            reread = await engine.tx.connection.fetchrow(
                f"SELECT version FROM {_qualified(bundle)}"
                " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
                document_id,
                engine.tenant_id,
            )
            if reread is None:
                raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
            conflict = errors.ConflictError(
                f"{entity_key} {current['name']} was modified concurrently"
                f" (current version: {reread['version']})"
            )
            conflict.details["current_version"] = int(reread["version"])
            raise conflict
        ctx = RequestHookContext(
            tenant_id=engine.tenant_id,
            user_id=engine.user_id,
            engine=engine,
            document_id=document_id,
        )
        await _flush_hook_side_effects(
            engine,
            ctx,
            entity_key=entity_key,
            document_id=document_id,
            action="deleted",
            changed={"name": current["name"]},
        )
        return None
    stamped = await engine.tx.connection.fetchrow(
        f"UPDATE {_qualified(bundle)}"
        " SET deleted_at = now(), modified_by = $1, modified_at = now(),"
        ' "version" = "version" + 1'
        " WHERE id = $2 AND tenant_id = $3 AND version = $4 AND deleted_at IS NULL"
        " RETURNING deleted_at, version",
        engine.user_id,
        document_id,
        engine.tenant_id,
        expected,
    )
    if stamped is None:
        reread = await engine.tx.connection.fetchrow(
            f"SELECT version FROM {_qualified(bundle)}"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            engine.tenant_id,
        )
        if reread is None:
            raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
        conflict = errors.ConflictError(
            f"{entity_key} {current['name']} was modified concurrently"
            f" (current version: {reread['version']})"
        )
        conflict.details["current_version"] = int(reread["version"])
        raise conflict
    ctx = RequestHookContext(
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        engine=engine,
        document_id=document_id,
    )
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action="deleted",
        changed={"name": current["name"]},
        docstatus=status,
    )
    stamped_doc = dict(current)
    stamped_doc["deleted_at"] = stamped["deleted_at"].isoformat()
    stamped_doc["version"] = int(stamped["version"])
    return stamped_doc
