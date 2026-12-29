"""Lifecycle actions: submit / cancel / amend + delete (§11)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import nullcontext
from typing import Any, NoReturn
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.custom_entities.links import linking_entity
from erp_core.data import NOW, Increment, delete, insert, update
from erp_core.engine import EngineHandle
from erp_core.hooks import HookEvent
from erp_core.kernel._workflow_moves import WorkflowMove, workflow_move
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.metadata.workflows import (
    cancels_by_transition,
    check_skip_reason,
    evaluate_transition_condition,
    find_available_transitions,
    first_state_with,
    invalid_workflow_refusal,
    place_in_workflow,
    transitions_from,
    workflow_needs_a_person,
    workflow_refusal,
)
from erp_core.outbox import workflow_event_type
from erp_core.tables import CHANGE_LOG

from erp_api.models import READABLE_STANDARD_FIELDS, get_write_spec
from erp_api.resource.children import (
    _child_request,
    _copy_child_rows,
    _delete_child_rows,
    _has_child_rows,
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
    _build_controller,
    _bundle_for,
    _ensure_action_allowed,
    _ensure_any_grant,
    _flush_hook_side_effects,
    _insert_outbox,
    _qualified,
    _readable_names,
    _record_clause,
    _strip_unreadable,
    entity_table,
    level0_field_names,
    reject_ledger_write,
    shared_document_ids,
)
from erp_api.resource.errors import (
    _column_types,
    _unique_index_columns,
    check_custom_values,
    coerce_column_values,
    reraise_db_error,
    validate_write_values,
)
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


def _reject_outdated_version(entity_key: str, current: Mapping[str, Any], sent: object) -> None:
    """409 with ``current_version`` when ``sent`` is not the document's version.

    Actions call this before they judge the document's state (#404): the
    loser of a race may load the document the winner already moved on, and
    must hear that it changed, not that its action is invalid. A missing
    or malformed ``sent`` passes: :func:`_require_action_version` reports it.
    """
    if isinstance(sent, bool) or not isinstance(sent, int) or sent == int(current["version"]):
        return
    conflict = errors.ConflictError(
        f"{entity_key} {current['name']} was modified concurrently"
        f" (current version: {current['version']})"
    )
    conflict.details["current_version"] = int(current["version"])
    raise conflict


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
    record clause so foreign or hidden rows read as 404, never 403. A row
    visible only through a share needs the action right on the share (403).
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
    await _ensure_action_allowed(engine, grants, bundle, document_id, rights[0])
    return bundle, _row_to_document(row, spec)


async def _lock_version_for_action(
    engine: EngineHandle,
    bundle: CompiledRequest,
    entity_key: str,
    document_id: UUID,
    *,
    expected: int,
    for_delete: bool = False,
) -> None:
    """Lock the row and enforce the caller's optimistic lock (issue #274).

    The entry check in the caller reads without a lock, so a concurrent
    commit between that read and this lock would otherwise slip through:
    the row lock serializes writers, and the locked version is compared
    against ``expected`` BEFORE any hook runs, raising the same 409 shape
    (with ``current_version``) as the entry check. Hook side-effects then
    move the version freely; the write guards on the post-hook re-read.

    Deleting a draft and amending take it too, before they touch another
    row (#404): else a submit in between has the child guard answer 400
    for the delete, and a delete in between is amended all the same.

    The lock is the one the write itself takes: ``FOR UPDATE`` only to
    delete the row (``for_delete``), else ``FOR NO KEY UPDATE``. That lets
    foreign keys check the row: someone deleting a warehouse this document
    links to must not wait here while the document's posting waits for the
    warehouse.
    """
    row_query = (
        f"SELECT version, name FROM {_qualified(bundle)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    query = f"{row_query} FOR UPDATE" if for_delete else f"{row_query} FOR NO KEY UPDATE"
    row = await engine.tx.connection.fetchrow(query, document_id, engine.tenant_id)
    if row is None:
        raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
    _reject_outdated_version(entity_key, row, expected)


async def _move_document(
    engine: EngineHandle,
    bundle: CompiledRequest,
    entity_key: str,
    document_id: UUID,
    *,
    expected: int,
    docstatus: int,
    state: str | None,
    hook_events: tuple[HookEvent, HookEvent] | None,
) -> tuple[RequestHookContext, int]:
    """Lock, run the hooks and store the new lifecycle state; the caller checked it.

    The only code that moves a document: submit, cancel and every workflow
    transition end here, so ``docstatus`` and ``workflow_state`` are always
    written together, under the declaration the kernel's workflow rule asks
    for (:mod:`erp_core.kernel._workflow_moves`). An entity loaded without a
    workflow declares nothing: if one was activated since, the kernel refuses
    the write. Returns the hook context, for the outbox, and the new version.
    """
    doc: dict[str, Any] = {"docstatus": docstatus, "workflow_state": state}
    ctx = RequestHookContext(
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        engine=engine,
        document_id=document_id,
    )
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    # Lock the row before hooks run: hook side-effects move the version
    # through raw SQL (see the post-hook guard below), so concurrent writers
    # must queue behind this transaction, and a commit between the entry
    # check and this lock still 409s instead of reading as our own effect.
    await _lock_version_for_action(engine, bundle, entity_key, document_id, expected=expected)
    for event in hook_events or ():
        await engine.registries.hooks.dispatch(entity_key, event, doc, ctx, controller=controller)
    # Hooks may move the row (receipts completing orders); the kernel's
    # version rule bumps on every such content change, so
    # guard the write on the post-hook version, not the entry one. A stale
    # caller still fails fast at the entry check above, and a concurrent
    # commit in between still misses below and 409s (issue #274, round 5).
    version_sql = (
        f"SELECT version FROM {_qualified(bundle)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    guarded = await engine.tx.connection.fetchval(version_sql, document_id, engine.tenant_id)
    if guarded is None:
        raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
    field_names = set(bundle.spec.writable) | set(bundle.spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, bundle)
    move = WorkflowMove(engine.tenant_id, entity_key, document_id, docstatus, state)
    try:
        with workflow_move(move) if bundle.entity.workflow else nullcontext():
            updated = await update(
                engine.tx.connection,
                entity_table(bundle),
                document_id,
                {
                    "docstatus": docstatus,
                    "workflow_state": state,
                    "modified_by": engine.user_id,
                    "modified_at": NOW,
                    "version": Increment(1),
                },
                where={"version": int(guarded), "deleted_at": None},
            )
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    if updated is None:
        reread = await engine.tx.connection.fetchval(version_sql, document_id, engine.tenant_id)
        if reread is None:
            raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
        conflict = errors.ConflictError(
            f"{entity_key} document was modified concurrently (current version: {reread})"
        )
        conflict.details["current_version"] = int(reread)
        raise conflict
    return ctx, int(updated["version"])


async def _run_plain_action(
    engine: EngineHandle,
    bundle: CompiledRequest,
    entity_key: str,
    document_id: UUID,
    current: Mapping[str, Any],
    *,
    action: str,
    expected: int,
    hook_events: tuple[HookEvent, HookEvent],
    skip_workflow: str | None,
) -> dict[str, Any]:
    """Store a checked submit or cancel and write its outbox event.

    Without a workflow the document ends without a ``workflow_state``: one
    left by a workflow that is gone would disagree if it came back. With one,
    only a cancel the workflow has no transition for, or a system call with
    ``skip_workflow``, gets here; the document then takes the first state
    with the new ``docstatus`` (none when the workflow has none).
    """
    event, docstatus = _ACTION_EVENTS[action]
    workflow = bundle.entity.workflow or None
    state = first_state_with(workflow, docstatus) if workflow else None
    ctx, version = await _move_document(
        engine,
        bundle,
        entity_key,
        document_id,
        expected=expected,
        docstatus=docstatus,
        state=state,
        hook_events=hook_events,
    )
    skipped = skip_workflow if workflow else None
    if skipped is not None:
        await insert(
            engine.tx.connection,
            CHANGE_LOG,
            {
                "entity": bundle.entity.audit_name,
                "document_id": document_id,
                "action": "workflow_skip",
                "diff": json.dumps(
                    {
                        "reason": skipped,
                        "action": action,
                        "from_state": current.get("workflow_state"),
                        "to_state": state,
                    }
                ),
                "actor": engine.user_id,
            },
        )
    # The outbox carries the standard event type (``submitted``/``cancelled``
    # per ARCHITECTURE.md §13.2), not the route action name: routes, rights
    # and hooks use ``action`` (``submit``), the event log uses ``event``.
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action=event,
        changed={"docstatus": docstatus},
        docstatus=docstatus,
        extra={"workflow_skipped": skipped} if skipped is not None else None,
        version=version,
    )
    return await read_document(engine, entity_key, document_id)


def _refuse_invalid_workflow(bundle: CompiledRequest, entity_key: str) -> None:
    """No document moves while the tenant's own workflow is invalid (#424).

    Its approvals cannot be judged, and the plain actions would skip them.
    """
    problem = bundle.entity.workflow_problem
    if problem is not None:
        raise invalid_workflow_refusal(entity_key, problem)


async def _refuse_outside_workflow(
    engine: EngineHandle, bundle: CompiledRequest, entity_key: str, current: dict[str, Any]
) -> NoReturn:
    """Raise the 400 that names the workflow actions the caller can take now.

    Called after the rights and the version (#404).
    """
    workflow = _workflow_of(bundle, entity_key=entity_key)
    try:
        grants = await _bundle_for(engine, entity_key)
        await _ensure_any_grant(
            grants,
            engine=engine,
            entity_key=entity_key,
            right=_TRANSITION_RIGHT,
            document_id=current["id"],
        )
        await _ensure_action_allowed(
            engine, grants, bundle, UUID(str(current["id"])), _TRANSITION_RIGHT
        )
        available = find_available_transitions(
            workflow, doc=current, roles=engine.roles, user=_condition_user(engine)
        )
    except errors.PermissionDenied:
        available = []
    raise workflow_refusal(
        workflow, entity_key=entity_key, name=str(current["name"]), available=available
    )


async def submit_document(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    body: dict[str, Any],
    *,
    skip_workflow: str | None = None,
) -> dict[str, Any]:
    """Submit a draft: docstatus 0 -> 1, then immutable except allow_on_submit.

    Refused while the entity has an approval workflow, whose transitions
    submit instead. ``skip_workflow`` is the SDK's option for system code
    (:func:`erp_core.sdk.submit_document`); no route passes it.
    """
    check_skip_reason(skip_workflow)
    expected = _require_action_version(body, entity_key=entity_key, action="submit")
    bundle, current = await _load_for_action(
        engine, entity_key, document_id, rights=_ACTION_RIGHTS["submit"], action="submit"
    )
    if not bundle.entity.is_submittable:
        raise errors.ValidationError(
            f"{entity_key} is not submittable in v0",
            field_errors=[{"field": "docstatus", "message": "entity is not submittable"}],
        )
    _reject_outdated_version(entity_key, current, expected)
    if int(current["docstatus"]) != 0:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is already submitted or cancelled",
            field_errors=[{"field": "docstatus", "message": "only drafts can be submitted"}],
        )
    if bundle.entity.workflow and skip_workflow is None:
        _refuse_invalid_workflow(bundle, entity_key)
        await _refuse_outside_workflow(engine, bundle, entity_key, current)
    return await _run_plain_action(
        engine,
        bundle,
        entity_key,
        document_id,
        current,
        action="submit",
        expected=expected,
        hook_events=("before_submit", "on_submit"),
        skip_workflow=skip_workflow,
    )


async def cancel_document(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    body: dict[str, Any],
    *,
    skip_workflow: str | None = None,
) -> dict[str, Any]:
    """Cancel a submitted document: docstatus 1 -> 2 with reversing hooks.

    Refused while the entity's workflow has a transition into a cancelled
    state; a workflow without one leaves the cancel to the ``cancel`` right.
    ``skip_workflow`` as in :func:`submit_document`.
    """
    check_skip_reason(skip_workflow)
    expected = _require_action_version(body, entity_key=entity_key, action="cancel")
    bundle, current = await _load_for_action(
        engine, entity_key, document_id, rights=_ACTION_RIGHTS["cancel"], action="cancel"
    )
    if not bundle.entity.is_submittable:
        raise errors.ValidationError(
            f"{entity_key} is not submittable in v0",
            field_errors=[{"field": "docstatus", "message": "entity is not submittable"}],
        )
    _reject_outdated_version(entity_key, current, expected)
    if skip_workflow is None:
        _refuse_invalid_workflow(bundle, entity_key)
    workflow = bundle.entity.workflow
    by_transition = bool(workflow) and cancels_by_transition(workflow or {})
    if by_transition and skip_workflow is None:
        await _refuse_outside_workflow(engine, bundle, entity_key, current)
    if int(current["docstatus"]) != 1:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is not submitted",
            field_errors=[
                {"field": "docstatus", "message": "only submitted documents can be cancelled"}
            ],
        )
    return await _run_plain_action(
        engine,
        bundle,
        entity_key,
        document_id,
        current,
        action="cancel",
        expected=expected,
        hook_events=("before_cancel", "on_cancel"),
        # Without a cancelling transition there is no workflow step to skip.
        skip_workflow=skip_workflow if by_transition else None,
    )


async def amend_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any]:
    """Amend a cancelled document: copy it into a new NAME-1 draft.

    The amendment is a creation (needs the ``create`` right on top of
    ``read``), named ``<original>-<n>`` so the link to the cancelled
    original stays derivable; the outbox payload records ``amended_from``.
    Under an approval workflow it starts in the initial state, like any new
    document: the original's approval does not carry over.
    """
    expected = _require_action_version(body, entity_key=entity_key, action="amend")
    bundle, current = await _load_for_action(
        engine,
        entity_key,
        document_id,
        # A scope names ``amend`` besides ``create``; for people it is the same right.
        rights=(*_ACTION_RIGHTS["amend"], *(("amend",) if engine.account else ())),
        action="amend",
    )
    if not bundle.entity.is_submittable:
        raise errors.ValidationError(
            f"{entity_key} is not submittable in v0",
            field_errors=[{"field": "docstatus", "message": "entity is not submittable"}],
        )
    _reject_outdated_version(entity_key, current, expected)
    if int(current["docstatus"]) != 2:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is not cancelled",
            field_errors=[
                {"field": "docstatus", "message": "only cancelled documents can be amended"}
            ],
        )
    # The source stays as read until the copy commits; amends of it queue here.
    await _lock_version_for_action(engine, bundle, entity_key, document_id, expected=expected)
    spec = bundle.spec
    # Hooks count only the values the document holds as copied.
    source = {
        key: current[key] for key in spec.writable if key in current and current[key] is not None
    }
    validated = validate_write_values(entity_key, spec, source)
    # What is empty on the original stays empty: its default does not come back.
    validated |= {key: None for key in validated if current.get(key) is None}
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
    initial_state = first_state_with(bundle.entity.workflow, 0) if bundle.entity.workflow else None
    if initial_state is not None:
        doc["workflow_state"] = initial_state
    # Hooks must not default over what is copied (#436). Rows are copied after
    # the insert, so they are counted here.
    copied = {key for key, value in source.items() if value != ""}
    child_bundles = {
        field_name: await _child_request(engine, child_key)
        for field_name, child_key in spec.child_targets.items()
    }
    for field_name, child_bundle in child_bundles.items():
        if await _has_child_rows(
            engine, child_bundle=child_bundle, parent_id=document_id, parent_field=field_name
        ):
            copied.add(field_name)
    ctx = RequestHookContext(
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        engine=engine,
        provided_fields=frozenset(copied),
        amended_from=current,
    )
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, "before_validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "before_insert", doc, ctx, controller=controller)
    column_types = await _column_types(
        engine.tx.connection, bundle.schema, bundle.table, etag=bundle.etag
    )
    stored_columns, stored_custom = spec.split_storage(
        {key: value for key, value in doc.items() if key in spec.writable}
    )
    # Hook mutations bypass the write model: coerce them with the create
    # semantics (issue #277), so garbage is a 400 naming the field.
    stored_columns = coerce_column_values(
        entity_key, spec, stored_columns, column_types=column_types
    )
    check_custom_values(entity_key, spec, stored_custom)
    # What no write may set goes over as it is: no hook or caller can fill it again.
    stored_custom |= {
        key: current[key]
        for key in spec.custom_fields
        if key in spec.read_only and current.get(key) is not None
    }
    row_values: dict[str, Any] = {
        "name": amended_name,
        "workflow_state": initial_state,
        "owner_id": engine.user_id,
        "created_by": engine.user_id,
        "modified_by": engine.user_id,
    }
    for name in spec.column_fields:
        if name in stored_columns:
            row_values[name] = _bind_value(stored_columns[name])
    row_values["custom"] = json.dumps(stored_custom, default=_json_default)
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, bundle)
    try:
        row = await insert(engine.tx.connection, entity_table(bundle), row_values)
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    amended_id = UUID(str(row["id"]))
    # after_insert hooks resolve their document through the context (or
    # the in-memory name, like creates do): stamp both before dispatching,
    # or hooks such as the sales totals recalculation fail with a 500.
    doc["name"] = amended_name
    ctx.document_id = amended_id
    # The amendment owns its own rows: copy each table field so editing
    # the draft never touches the cancelled original's children.
    for field_name, child_bundle in child_bundles.items():
        await _copy_child_rows(
            engine,
            child_bundle=child_bundle,
            source_parent_id=document_id,
            target_parent_id=amended_id,
            parent_field=field_name,
        )
    await hooks.dispatch(entity_key, "after_insert", doc, ctx, controller=controller)
    changed = {key: value for key, value in doc.items() if key in spec.writable or key == "name"}
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=amended_id,
        action="amended",
        changed=changed,
        version=int(row["version"]),
        extra={
            "amended_from": {"id": str(document_id), "name": base_name},
        },
    )
    return await read_document(engine, entity_key, amended_id)


def _still_linked(entity_key: str, current: Mapping[str, Any]) -> errors.ConflictError:
    return errors.ConflictError(
        f"{entity_key} {current['name']} cannot be deleted: other records still link to it"
    )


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
    _reject_outdated_version(entity_key, current, expected)
    status = int(current["docstatus"])
    if status == 1:
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is submitted: cancel it before deleting",
            field_errors=[
                {"field": "docstatus", "message": "submitted documents cannot be deleted"}
            ],
        )
    ctx = RequestHookContext(
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        engine=engine,
        document_id=document_id,
    )
    doc = dict(current)
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    hooks = engine.registries.hooks
    if status == 0:
        # Lock first: the child guard refuses once the draft is submitted.
        await _lock_version_for_action(
            engine, bundle, entity_key, document_id, expected=expected, for_delete=True
        )
        await hooks.dispatch(entity_key, "before_delete", doc, ctx, controller=controller)
        # Links without a foreign key; the others are refused by the database below.
        if await linking_entity(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            entity_key=entity_key,
            record_id=document_id,
        ):
            raise _still_linked(entity_key, current)
        try:
            for child_key in bundle.spec.child_targets.values():
                child_bundle = await _child_request(engine, child_key)
                await _delete_child_rows(engine, bundle=child_bundle, parent_id=document_id)
            deleted = await delete(
                engine.tx.connection,
                entity_table(bundle),
                document_id,
                where={"version": expected, "deleted_at": None},
            )
        except (asyncpg.ForeignKeyViolationError, asyncpg.RestrictViolationError) as exc:
            # A link with `on_delete: restrict` (the default) still points here,
            # or a hand-written key at one of the child rows.
            raise _still_linked(entity_key, current) from exc
        except asyncpg.PostgresError as exc:
            reraise_db_error(entity_key, exc, unique_columns={}, field_names=set())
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
        await hooks.dispatch(entity_key, "after_delete", doc, ctx, controller=controller)
        await _flush_hook_side_effects(
            engine,
            ctx,
            entity_key=entity_key,
            document_id=document_id,
            action="deleted",
            changed={"name": current["name"]},
            version=expected,
        )
        return None
    await hooks.dispatch(entity_key, "before_delete", doc, ctx, controller=controller)
    try:
        stamped = await update(
            engine.tx.connection,
            entity_table(bundle),
            document_id,
            {
                "deleted_at": NOW,
                "modified_by": engine.user_id,
                "modified_at": NOW,
                "version": Increment(1),
            },
            where={"version": expected, "deleted_at": None},
        )
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns={}, field_names=set())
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
    await hooks.dispatch(entity_key, "after_delete", doc, ctx, controller=controller)
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action="deleted",
        changed={"name": current["name"]},
        docstatus=status,
        version=int(stamped["version"]),
    )
    grants = await _bundle_for(engine, entity_key)
    stamped_doc = dict(current)
    stamped_doc["deleted_at"] = stamped["deleted_at"].isoformat()
    stamped_doc["version"] = int(stamped["version"])
    readable = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=bundle.spec, compiled=bundle.entity
    )
    if str(document_id) in await shared_document_ids(engine, entity_key=entity_key):
        readable |= level0_field_names(bundle.entity)
    return _strip_unreadable(stamped_doc, readable=readable)


# ---------------------------------------------------------------------------
# Workflow transitions (§16)
# ---------------------------------------------------------------------------

#: Rights a workflow transition needs on top of its listed roles: the
#: caller must hold ``write`` (owner-blind) like a PATCH, and the row
#: must stay visible under ``read`` (foreign rows read as 404).
_TRANSITION_RIGHT = "write"
_WORKFLOW_RIGHTS: tuple[str, ...] = (_TRANSITION_RIGHT, "read")


def _workflow_of(bundle: CompiledRequest, *, entity_key: str) -> dict[str, Any]:
    """Return the entity's effective workflow or raise 404 for no workflow."""
    workflow = bundle.entity.workflow
    if not isinstance(workflow, dict) or not workflow:
        raise errors.NotFound(f"{entity_key} has no workflow in v0")
    return dict(workflow)


def _workflow_state(
    workflow: dict[str, Any], state_name: str | None, *, entity_key: str
) -> dict[str, Any]:
    """Find one state definition by name (400 when the row names none)."""
    for state in workflow.get("states", []):
        if isinstance(state, dict) and state.get("name") == state_name:
            return dict(state)
    raise errors.ValidationError(
        f"{entity_key} has no workflow state {state_name!r}",
        field_errors=[{"field": "workflow_state", "message": "unknown workflow state"}],
    )


def _condition_user(engine: EngineHandle) -> dict[str, Any]:
    """``user`` as a transition condition sees it."""
    return {"id": str(engine.user_id), "roles": list(engine.roles)}


def _require_transition_role(
    engine: EngineHandle, entity_key: str, transitions: list[dict[str, Any]]
) -> dict[str, Any]:
    """The first of ``transitions`` a role of the caller may take (403 when none)."""
    held = set(engine.roles)
    for transition in transitions:
        if not held.isdisjoint(transition.get("roles") or []):
            return transition
    allowed = sorted({role for item in transitions for role in item.get("roles") or []})
    raise errors.PermissionDenied(f"Requires one of {allowed} on {entity_key}")


async def run_workflow_transition(
    engine: EngineHandle, entity_key: str, document_id: UUID, action: str, body: dict[str, Any]
) -> dict[str, Any]:
    """Run one workflow transition (``POST .../actions/{action}``, §16).

    Checks the caller's roles, the optimistic lock, the current state, the
    transition condition and ``require_comment`` (the comment is stored
    through the comments); docstatus changes run the same submit/cancel
    hooks as :func:`submit_document`/:func:`cancel_document` and every
    transition emits ``{entity}.workflow.{state}`` plus
    ``{entity}.workflow.transition`` through the outbox.

    A step is taken by somebody who holds one of its roles. A service account
    holds none, so it takes no step (ADR 0014). It learns so whatever its scopes
    are, as far as it can read the document.
    """
    rights = _WORKFLOW_RIGHTS if engine.account is None else ("read",)
    bundle, current = await _load_for_action(
        engine, entity_key, document_id, rights=rights, action=action
    )
    _refuse_invalid_workflow(bundle, entity_key)
    workflow = _workflow_of(bundle, entity_key=entity_key)
    # The same name may leave several states, each with its own roles.
    named = [item for item in workflow.get("transitions", []) if item.get("name") == action]
    if not named:
        raise errors.NotFound(f"Unknown {entity_key} action {action!r}")
    if engine.account is not None:
        raise workflow_needs_a_person(entity_key)
    # Roles first: without one, neither the state nor the version shows.
    _require_transition_role(engine, entity_key, named)
    _reject_outdated_version(entity_key, current, body.get("version"))
    old_docstatus = int(current["docstatus"])
    stored_state = current.get("workflow_state")
    current_state = place_in_workflow(workflow, docstatus=old_docstatus, stored=stored_state)
    open_now = [
        item
        for item in transitions_from(workflow, docstatus=old_docstatus, stored=stored_state)
        if item.get("name") == action
    ]
    if not open_now:
        needed = " or ".join(repr(item.get("from")) for item in named)
        raise errors.ValidationError(
            f"{entity_key} {current['name']} is in state {current_state or stored_state!r}:"
            f" transition {action!r} needs {needed}",
            field_errors=[{"field": "action", "message": f"transition needs state {needed}"}],
        )
    transition = _require_transition_role(engine, entity_key, open_now)
    expected = _require_action_version(body, entity_key=entity_key, action=action)
    target = _workflow_state(workflow, transition.get("to"), entity_key=entity_key)
    new_docstatus = int(target.get("docstatus", 0))
    # Before the condition, so that a module can say what is wrong in its own words.
    await engine.registries.hooks.dispatch(
        entity_key,
        "before_transition",
        {
            "transition": action,
            "from_state": current_state,
            "to_state": str(target["name"]),
            "docstatus": new_docstatus,
        },
        RequestHookContext(
            tenant_id=engine.tenant_id,
            user_id=engine.user_id,
            engine=engine,
            document_id=document_id,
        ),
    )
    condition = transition.get("condition")
    if isinstance(condition, str) and condition.strip():
        satisfied = evaluate_transition_condition(
            condition,
            doc=current,
            user=_condition_user(engine),
        )
        if not satisfied:
            raise errors.ValidationError(
                f"{entity_key} {current['name']} does not meet the condition for {action!r}",
                field_errors=[{"field": "action", "message": "condition not met"}],
            )
    comment = body.get("comment")
    if transition.get("require_comment") and (not isinstance(comment, str) or not comment.strip()):
        raise errors.ValidationError(
            f"{entity_key} transition {action!r} needs a comment",
            field_errors=[{"field": "comment", "message": "this transition needs a comment"}],
        )
    hook_events: tuple[HookEvent, HookEvent] | None = None
    if old_docstatus == 0 and new_docstatus == 1:
        hook_events = ("before_submit", "on_submit")
    elif old_docstatus == 1 and new_docstatus == 2:
        hook_events = ("before_cancel", "on_cancel")
    ctx, version = await _move_document(
        engine,
        bundle,
        entity_key,
        document_id,
        expected=expected,
        docstatus=new_docstatus,
        state=str(target["name"]),
        hook_events=hook_events,
    )
    if isinstance(comment, str) and comment.strip():
        from erp_api.resource.comments import create_comment as _create_comment

        await _create_comment(engine, entity_key, document_id, {"body": comment.strip()})
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action="workflow.transition",
        changed={"workflow_state": transition.get("to")},
        docstatus=new_docstatus,
        extra={
            "from_state": current_state,
            "to_state": transition.get("to"),
            "transition": action,
        },
        version=version,
    )
    await _insert_outbox(
        engine.tx,
        tenant_id=engine.tenant_id,
        event_type=workflow_event_type(entity_key, str(transition.get("to"))),
        entity_key=entity_key,
        document_id=document_id,
        payload={
            "values": {"workflow_state": transition.get("to")},
            "docstatus": new_docstatus,
            "actor": str(engine.user_id),
            "from_state": current_state,
            "transition": action,
            "version": version,
        },
    )
    if old_docstatus != new_docstatus:
        kind = "submitted" if new_docstatus == 1 else "cancelled"
        await _insert_outbox(
            engine.tx,
            tenant_id=engine.tenant_id,
            event_type=f"{entity_key}.{kind}",
            entity_key=entity_key,
            document_id=document_id,
            payload={
                "values": {"docstatus": new_docstatus},
                "docstatus": new_docstatus,
                "actor": str(engine.user_id),
                "transition": action,
                "version": version,
            },
        )
    on_success = transition.get("on_success")
    if isinstance(on_success, str) and on_success.strip():
        await _insert_outbox(
            engine.tx,
            tenant_id=engine.tenant_id,
            event_type=f"{entity_key}.{on_success.strip()}",
            entity_key=entity_key,
            document_id=document_id,
            payload={
                "values": {"workflow_state": transition.get("to")},
                "docstatus": new_docstatus,
                "actor": str(engine.user_id),
                "transition": action,
                "version": version,
            },
        )
    return await read_document(engine, entity_key, document_id)
