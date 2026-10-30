"""Create and optimistic-locking update through the §11 lifecycle."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

import asyncpg
from erp_core import errors, naming
from erp_core.hooks import HookContext
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import can, forbidden, writable_fields

from erp_api.models import get_write_spec
from erp_api.resource.children import (
    _insert_child_rows,
    _prepare_child_rows,
    _require_parent_entity,
    _save_child_diff,
)
from erp_api.resource.common import (
    _bind_value,
    _check_entity_key,
    _check_identifier,
    _json_default,
    _split_table,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    EngineHandle,
    _build_controller,
    _bundle_for,
    _ensure_any_grant,
    _field_levels,
    _flush_hook_side_effects,
    _qualified,
    _reject_unwritable_fields,
)
from erp_api.resource.errors import _unique_index_columns, reraise_db_error, validate_write_values
from erp_api.resource.links import _child_link_existing, _validate_link_values
from erp_api.resource.read import read_document


# ---------------------------------------------------------------------------
# Hook context: the transaction-scoped world hooks observe (issue #5 contract)
# ---------------------------------------------------------------------------
@dataclass
class RequestHookContext:
    """A :class:`HookContext` over the request transaction.

    ``get`` reads through the same transaction (RLS applies), ``insert``
    creates through the engine so hooks and audit run, ``emit`` stages
    outbox rows for the same-transaction write, and ``sudo`` records its
    escalation (v0 has no privilege layers yet — see TODO(#26) — so it
    returns the same context and audits the reason instead of elevating).
    """

    tenant_id: UUID
    user_id: UUID | None
    engine: EngineHandle
    document_id: UUID | None = None
    staged_events: list[dict[str, Any]] = field(default_factory=list)
    escalations: list[str] = field(default_factory=list)

    async def get(self, entity: str, document_id: Any) -> Any:
        try:
            wanted = UUID(str(document_id))
        except ValueError as exc:
            raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
        return await read_document(self.engine, entity, wanted)

    async def insert(self, entity: str, values: Mapping[str, Any]) -> Any:
        child = RequestHookContext(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            engine=self.engine,
            staged_events=[],
            escalations=[],
        )
        # NOTE: the child context keeps its own document_id — copying it here
        # would retarget this request's outbox row at the nested document.
        document = await create_document(self.engine, entity, dict(values), hook_ctx=child)
        self.staged_events.extend(child.staged_events)
        self.escalations.extend(child.escalations)
        return document

    def emit(self, event_type: str, payload: Mapping[str, Any] | None = None) -> None:
        self.staged_events.append({"event_type": event_type, "payload": dict(payload or {})})

    def sudo(self, *, reason: str) -> HookContext:
        if not reason.strip():
            raise ValueError("sudo() requires a non-blank reason so the escalation is auditable")
        self.escalations.append(reason)
        return cast(HookContext, self)


# ---------------------------------------------------------------------------
# Create (§11)
# ---------------------------------------------------------------------------
async def create_document(
    engine: EngineHandle,
    entity_key: str,
    values: dict[str, Any],
    *,
    hook_ctx: RequestHookContext | None = None,
) -> dict[str, Any]:
    """Run the §11 create lifecycle and return the stored flat document."""
    _check_entity_key(entity_key)
    compiled, etag = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    grants = await _bundle_for(engine, entity_key)
    if not can(
        grants,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=entity_key,
        right="create",
        for_create=True,
    ):
        raise forbidden(entity_key, "create")
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    _require_parent_entity(bundle, entity_key, "create")
    levels = _field_levels(compiled)
    _reject_unwritable_fields(
        entity_key,
        values,
        writable=set(
            writable_fields(grants, roles=engine.roles, entity_key=entity_key, fields=levels)
        ),
        known={name for name, _ in levels},
    )
    parent_values = {key: value for key, value in values.items() if key not in spec.child_targets}
    child_raw = {key: value for key, value in values.items() if key in spec.child_targets}
    validated = validate_write_values(entity_key, spec, parent_values)
    prepared_children = await _prepare_child_rows(
        engine, entity_key=entity_key, parent_spec=spec, raw=child_raw, partial=False
    )
    await _validate_link_values(
        engine,
        entity_key=entity_key,
        compiled=compiled,
        spec=spec,
        values=validated,
    )
    for child_bundle, rows in prepared_children.values():
        for _, row_values in rows:
            await _validate_link_values(
                engine,
                entity_key=child_bundle.entity.key,
                compiled=child_bundle.entity,
                spec=child_bundle.spec,
                values=row_values,
            )
    columns, custom = spec.split_storage(validated)

    naming_rule = compiled.naming.get("series") if isinstance(compiled.naming, dict) else None
    if not isinstance(naming_rule, str) or not naming_rule:
        raise errors.IntegrationError(f"Entity {entity_key!r} has no naming series in v0")
    gap_free = (
        compiled.naming.get("gap_free", False) if isinstance(compiled.naming, dict) else False
    )
    columns["name"] = await naming.allocate_name(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        series=naming_rule,
        fields=validated,
        gap_free=bool(gap_free),
    )

    doc: dict[str, Any] = {"docstatus": 0, **columns, **custom}
    ctx = hook_ctx or RequestHookContext(
        tenant_id=engine.tenant_id, user_id=engine.user_id, engine=engine
    )
    controller = _build_controller(engine.registries, entity_key, doc)
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, "before_validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "before_insert", doc, ctx, controller=controller)

    stored_columns, stored_custom = spec.split_storage(
        {k: v for k, v in doc.items() if k in spec.writable}
    )
    insert_columns = ["tenant_id", "name", "owner_id", "created_by", "modified_by"]
    insert_values: list[Any] = [
        engine.tenant_id,
        doc["name"],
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
    unique_columns = await _unique_index_columns(engine.tx.connection, schema, table)
    try:
        row = await engine.tx.connection.fetchrow(
            f"INSERT INTO {_qualified(bundle)} ({quoted}) VALUES ({placeholders})"
            " RETURNING id, version",
            *insert_values,
        )
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    assert row is not None
    document_id = UUID(str(row["id"]))
    for field_name, (child_bundle, rows) in prepared_children.items():
        await _insert_child_rows(
            engine,
            bundle=child_bundle,
            parent_id=document_id,
            parent_field=field_name,
            rows=rows,
        )

    await hooks.dispatch(entity_key, "after_insert", doc, ctx, controller=controller)
    if ctx.document_id is None:
        ctx.document_id = document_id
    changed = {k: v for k, v in doc.items() if k in spec.writable or k == "name"}
    for field_name, (_, rows) in prepared_children.items():
        changed[field_name] = [values for _, values in rows]
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action="created",
        changed=changed,
    )
    return await read_document(engine, entity_key, document_id)


# ---------------------------------------------------------------------------
# Update (PATCH with optimistic locking)
# ---------------------------------------------------------------------------
async def patch_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any]:
    """Run the update lifecycle; 409 on stale ``version``, 404 when missing."""
    if "version" not in body:
        raise errors.ValidationError(
            f"PATCH {entity_key} requires the current 'version'",
            field_errors=[{"field": "version", "message": "this field is required"}],
        )
    expected = body["version"]
    if isinstance(expected, bool) or not isinstance(expected, int):
        raise errors.ValidationError(
            f"PATCH {entity_key} needs an integer 'version'",
            field_errors=[{"field": "version", "message": "must be an integer"}],
        )
    _check_entity_key(entity_key)
    compiled, etag = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    grants = await _bundle_for(engine, entity_key)
    _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="write")
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    _require_parent_entity(bundle, entity_key, "patch")
    current = await read_document(engine, entity_key, document_id)
    status = int(current["docstatus"])
    if status == 2:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is cancelled and read-only in v0",
            field_errors=[
                {"field": "docstatus", "message": "cancelled documents cannot be changed"}
            ],
        )
    if status == 1:
        attempted = {key for key in body if key != "version"}
        frozen = sorted(attempted - spec.allow_on_submit)
        if frozen:
            raise errors.ValidationError(
                f"{entity_key} {current['name']} is submitted:"
                f" {len(frozen)} field(s) cannot change after submit",
                field_errors=[
                    {"field": key, "message": f"field {key!r} is frozen after submit"}
                    for key in frozen
                ],
            )
    elif status != 0:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} has an unknown docstatus {status} in v0",
            field_errors=[{"field": "docstatus", "message": "unknown lifecycle state"}],
        )
    if int(current["version"]) != expected:
        conflict = errors.ConflictError(
            f"{entity_key} {current['name']} was modified concurrently"
            f" (current version: {current['version']})"
        )
        conflict.details["current_version"] = int(current["version"])
        raise conflict

    parent_body = {key: value for key, value in body.items() if key not in spec.child_targets}
    validated = validate_write_values(
        entity_key, spec, parent_body, exclude={"version"}, partial=True
    )
    child_raw = {key: value for key, value in body.items() if key in spec.child_targets}
    prepared_children = await _prepare_child_rows(
        engine, entity_key=entity_key, parent_spec=spec, raw=child_raw, partial=True
    )
    levels = _field_levels(compiled)
    _reject_unwritable_fields(
        entity_key,
        {key: value for key, value in body.items() if key != "version"},
        writable=set(
            writable_fields(grants, roles=engine.roles, entity_key=entity_key, fields=levels)
        ),
        known={name for name, _ in levels},
    )
    if not validated and not prepared_children:
        raise errors.ValidationError(
            f"PATCH {entity_key} carries no changes",
            field_errors=[{"field": "body", "message": "at least one writable field is required"}],
        )
    await _validate_link_values(
        engine,
        entity_key=entity_key,
        compiled=compiled,
        spec=spec,
        values=validated,
        existing=current,
    )
    for field_name, (child_bundle, rows) in prepared_children.items():
        child_existing = await _child_link_existing(
            engine, child_bundle=child_bundle, parent_id=document_id, parent_field=field_name
        )
        for row_id, row_values in rows:
            await _validate_link_values(
                engine,
                entity_key=child_bundle.entity.key,
                compiled=child_bundle.entity,
                spec=child_bundle.spec,
                values=row_values,
                existing=child_existing.get(row_id) if row_id is not None else None,
            )
    columns, custom = spec.split_storage(validated)
    doc = {**current, **columns, **custom}
    ctx = RequestHookContext(
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        engine=engine,
        document_id=document_id,
    )
    controller = _build_controller(engine.registries, entity_key, doc)
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, "before_validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "before_update", doc, ctx, controller=controller)

    stored_columns, stored_custom = spec.split_storage(
        {k: v for k, v in doc.items() if k in spec.writable}
    )
    assignments: list[str] = []
    params: list[Any] = []
    for name in spec.column_fields:
        if name in stored_columns:
            params.append(_bind_value(stored_columns[name]))
            assignments.append(f'"{_check_identifier("column", name)}" = ${len(params)}')
    params.append(json.dumps(stored_custom, default=_json_default))
    assignments.append(f'"custom" = ${len(params)}')
    params.append(engine.user_id)
    assignments.append(f'"modified_by" = ${len(params)}')
    assignments.append('"modified_at" = now()')
    assignments.append('"version" = "version" + 1')
    params.extend([document_id, engine.tenant_id, expected])
    id_pos, tenant_pos, version_pos = len(params) - 2, len(params) - 1, len(params)
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, schema, table)
    try:
        updated = await engine.tx.connection.fetchrow(
            f"UPDATE {_qualified(bundle)} SET {', '.join(assignments)}"
            f" WHERE id = ${id_pos} AND tenant_id = ${tenant_pos}"
            f" AND version = ${version_pos} AND deleted_at IS NULL"
            " RETURNING version",
            *params,
        )
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    if updated is None:
        reread = await engine.tx.connection.fetchrow(
            f"SELECT version FROM {_qualified(bundle)} WHERE id = $1 AND tenant_id = $2"
            " AND deleted_at IS NULL",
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

    for field_name, (child_bundle, rows) in prepared_children.items():
        await _save_child_diff(
            engine,
            entity_key=entity_key,
            field_name=field_name,
            child_bundle=child_bundle,
            parent_id=document_id,
            incoming=rows,
        )

    await hooks.dispatch(entity_key, "after_update", doc, ctx, controller=controller)
    changed = {**columns, **custom}
    for field_name, (_, rows) in prepared_children.items():
        changed[field_name] = [values for _, values in rows]
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action="updated",
        changed=changed,
    )
    return await read_document(engine, entity_key, document_id)
