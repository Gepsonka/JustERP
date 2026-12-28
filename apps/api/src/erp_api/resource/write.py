"""Create and optimistic-locking update through the §11 lifecycle."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, cast
from uuid import UUID

import asyncpg
from erp_core import errors, naming
from erp_core.data import NOW, Increment, insert, update, upsert
from erp_core.engine import EngineHandle
from erp_core.hooks import HookContext
from erp_core.kernel.validation import validate_kernel_document
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.metadata.workflows import place_in_workflow, workflow_needs_a_person
from erp_core.modules.features import FeaturesView
from erp_core.permissions import (
    can,
    fillable_fields,
    forbidden,
    share_allows,
)
from erp_core.services import ServiceRegistry
from erp_core.settings import (
    get_settings_model,
    settings_defaults,
    snapshot_from_stored,
)

from erp_api.models import WriteSpec, get_write_spec
from erp_api.resource.attachments import (
    claim_attachment_fields,
    parse_attachment_claims,
    sync_attachment_fields,
)
from erp_api.resource.children import (
    _insert_child_rows,
    _prepare_child_rows,
    _require_parent_entity,
    _save_child_diff,
)
from erp_api.resource.common import (
    _bind_value,
    _check_entity_key,
    _custom_changes,
    _json_default,
    _split_table,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    _build_controller,
    _bundle_for,
    _ensure_action_allowed,
    _ensure_any_grant,
    _field_levels,
    _flush_hook_side_effects,
    _qualified,
    _reject_unwritable_fields,
    entity_table,
    reject_ledger_write,
    user_permission_link_defaults,
    writable_names,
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
from erp_api.resource.line_links import check_line_links
from erp_api.resource.links import _child_link_existing, _naming_row, _validate_link_values
from erp_api.resource.read import read_document


def _reject_workflow_state_write(entity_key: str, body: Mapping[str, Any]) -> None:
    """Reject direct ``workflow_state`` writes (§16).

    The state only changes through ``POST .../actions/{action}``; a new
    document starts in the workflow's initial state. The write model
    would reject the unknown field anyway — this names the reason.
    """
    if "workflow_state" in body:
        raise errors.ValidationError(
            f"{entity_key} workflow_state changes only through a transition"
            " (POST .../actions/{action})",
            field_errors=[
                {
                    "field": "workflow_state",
                    "message": "workflow_state is engine-managed: use a transition action",
                }
            ],
        )


def _workflow_edit_check(
    entity_key: str,
    compiled: CompiledEntity,
    current: Mapping[str, Any],
    body: Mapping[str, Any],
    *,
    roles: tuple[str, ...] | list[str],
    for_account: bool = False,
) -> None:
    """Enforce per-state edit rights on the write path (§16).

    In a workflow state only the listed roles may edit, and fields the
    state lists read-only stay locked. ``edit_roles`` omitted means no
    workflow restriction (docstatus rules still apply); an empty list
    locks the state to transitions only.
    """
    workflow = compiled.workflow
    if not isinstance(workflow, dict) or not workflow:
        return
    states = workflow.get("states", [])
    if not isinstance(states, list):
        return
    current_state = place_in_workflow(
        workflow, docstatus=int(current["docstatus"]), stored=current.get("workflow_state")
    )
    definition: dict[str, Any] | None = None
    for state in states:
        if isinstance(state, dict) and state.get("name") == current_state:
            definition = dict(state)
            break
    if definition is None:
        return
    edit_roles = definition.get("edit_roles")
    if edit_roles is not None:
        allowed = {str(role) for role in edit_roles}
        if allowed.isdisjoint(set(roles)):
            if for_account:
                raise workflow_needs_a_person(entity_key)
            raise errors.PermissionDenied(
                f"State {current_state!r} of {entity_key} is editable"
                f" only by {sorted(allowed) or 'nobody (transitions only)'}"
            )
    locked = {str(name) for name in definition.get("read_only", []) or []}
    attempted = locked.intersection(set(body) - {"version"})
    if attempted:
        raise errors.ValidationError(
            f"{entity_key} {current.get('name')} is in state {current_state!r}:"
            f" {len(attempted)} field(s) are read-only in this state",
            field_errors=[
                {
                    "field": name,
                    "message": f"field {name!r} is read-only in state {current_state!r}",
                }
                for name in sorted(attempted)
            ],
        )


# ---------------------------------------------------------------------------
# Hook context: the transaction-scoped world hooks observe (issue #5 contract)
# ---------------------------------------------------------------------------
@dataclass
class RequestHookContext:
    """A :class:`HookContext` over the request transaction.

    ``get`` reads through the same transaction (tenant scoping applies), ``insert``
    creates through the engine so hooks and audit run, ``emit`` stages
    outbox rows for the same-transaction write, and ``sudo`` records its
    escalation (v0 has no privilege layers yet — see TODO(#26) — so it
    returns the same context and audits the reason instead of elevating).
    """

    tenant_id: UUID
    user_id: UUID | None
    engine: EngineHandle
    document_id: UUID | None = None
    #: Field names the new document already has a value for: what the client
    #: sent on a create (issue #64), or what an amendment copied, tables with
    #: rows included (issue #436). A default may only fill the others.
    provided_fields: frozenset[str] = frozenset()
    #: The fields this create or update empties: the client sent them as ``null``.
    emptied_fields: frozenset[str] = frozenset()
    #: The fields this create or update names, with their values unchanged or not.
    sent_fields: frozenset[str] = frozenset()
    #: On an amendment, the header of the cancelled original as stored.
    amended_from: Mapping[str, Any] | None = None
    #: On a create, the rows the new document gets, by table field.
    new_rows: Mapping[str, Sequence[Mapping[str, Any]]] = field(default_factory=dict)
    staged_events: list[dict[str, Any]] = field(default_factory=list)
    escalations: list[str] = field(default_factory=list)
    settings_cache: dict[str, Any] = field(default_factory=dict)

    @property
    def features(self) -> FeaturesView:
        """Tenant-scoped feature facade over this request (``ARCHITECTURE.md`` §9.12).

        ``await ctx.features.available("id")`` gates optional behavior;
        ``await ctx.features.call(...)`` degrades (typed skip) instead of
        raising when the provider is absent. Enablement loads on this
        request's connection and is cached per process and tenant.
        """
        return self.engine.tx.features

    @property
    def services(self) -> ServiceRegistry:
        """Process-wide services; ``services.optional(name)`` never raises."""
        return self.engine.registries.services

    async def get(self, entity: str, document_id: Any) -> Any:
        """Read one document of ``entity``; an unparsable id is NotFound."""
        try:
            wanted = UUID(str(document_id))
        except ValueError as exc:
            raise errors.NotFound(
                f"Unknown {entity} document {document_id!r}",
                code="not_found",
                params={"entity": entity},
            ) from exc
        return await read_document(self.engine, entity, wanted)

    async def insert(self, entity: str, values: Mapping[str, Any]) -> Any:
        """Create a nested document through the write path, staging its events here."""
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
        """Stage an outbox event that commits with this request."""
        self.staged_events.append({"event_type": event_type, "payload": dict(payload or {})})

    def sudo(self, *, reason: str) -> HookContext:
        """Return a context that bypasses permission checks; ``reason`` is audited."""
        if not reason.strip():
            raise ValueError("sudo() requires a non-blank reason so the escalation is auditable")
        self.escalations.append(reason)
        return cast("HookContext", self)

    async def settings(self, entity: str) -> Any:
        """Load the tenant's frozen settings snapshot for ``entity`` (issue #37).

        ``entity`` must be a singleton entity key. The snapshot never
        creates the row — a tenant without a stored document reads the
        compiled defaults — and it is cached per request, so reading the
        same settings twice costs one query. Unknown or non-singleton
        entity keys raise a clear error.
        """
        cached = self.settings_cache.get(entity)
        if cached is not None:
            return cached
        snapshot = await load_settings_snapshot(self.engine, entity)
        self.settings_cache[entity] = snapshot
        return snapshot


# ---------------------------------------------------------------------------
# Singleton settings documents (issue #37)
# ---------------------------------------------------------------------------


def singleton_settings_path(entity_key: str) -> str:
    """Public settings URL for one singleton entity."""
    return f"/api/v1/settings/{entity_key}"


def _singleton_resource_message(entity_key: str) -> str:
    return f"singleton entity {entity_key}: use {singleton_settings_path(entity_key)}"


def _not_singleton_message(entity_key: str) -> str:
    return f"{entity_key} is not a singleton entity: use /api/v1/resource/{entity_key}"


async def _require_singleton(engine: EngineHandle, entity_key: str) -> tuple[CompiledEntity, str]:
    """Compile ``entity_key`` and reject non-singleton keys (400)."""
    _check_entity_key(entity_key)
    compiled, etag = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    if not compiled.singleton:
        raise errors.ValidationError(_not_singleton_message(entity_key))
    return compiled, etag


async def reject_singleton_resource(engine: EngineHandle, entity_key: str) -> None:
    """Reject generic resource list/create/delete for singleton entities (400).

    Unknown entities keep their 404 from metadata compilation; singleton
    entities get a clear redirect to their settings endpoint.
    """
    _check_entity_key(entity_key)
    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    if compiled.singleton:
        raise errors.ValidationError(_singleton_resource_message(entity_key))


async def ensure_settings_document(
    engine: EngineHandle, entity_key: str, *, right: str = "read"
) -> UUID:
    """Return the tenant's singleton document id, lazily creating it.

    Creation seeds the row from the compiled field defaults in the
    caller's transaction and runs the create hooks, audit hook and the
    ``created`` outbox event exactly like a resource create. Concurrent
    first reads are idempotent: the insert is ``ON CONFLICT DO NOTHING``
    on the ``(tenant_id)`` unique index of every singleton table and
    the loser reads the winner's row. The caller must hold ``right``
    (``read`` for GET, ``write`` for PATCH) before any row is created.
    """
    compiled, etag = await _require_singleton(engine, entity_key)
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right=right)
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    row = await engine.tx.connection.fetchrow(
        f"SELECT id FROM {_qualified(bundle)} WHERE tenant_id = $1 AND deleted_at IS NULL LIMIT 1",
        engine.tenant_id,
    )
    if row is not None:
        return UUID(str(row["id"]))
    # ``null`` would say that somebody emptied the field, so only fields with a
    # real compiled default join the seed body; the others stay NULL.
    defaults = {
        name: value for name, value in settings_defaults(compiled).items() if value is not None
    }
    validated = validate_write_values(entity_key, spec, defaults)
    await drop_gone_link_defaults(engine, compiled, [validated])
    columns, custom = spec.split_storage(validated)
    naming_rule = compiled.naming.get("series") if isinstance(compiled.naming, dict) else None
    # The compiler guarantees a fixed literal series here (or no naming at
    # all); the row name never varies, so no series counter is allocated.
    if isinstance(naming_rule, str) and naming_rule.strip():
        name = naming_rule.strip()
    else:
        name = entity_key
    doc: dict[str, Any] = {"docstatus": 0, **columns, **custom}
    await validate_kernel_document(
        entity_key, doc, services=engine.services, features=engine.features
    )
    ctx = RequestHookContext(tenant_id=engine.tenant_id, user_id=engine.user_id, engine=engine)
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, "before_validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "before_insert", doc, ctx, controller=controller)
    column_types = await _column_types(engine.tx.connection, schema, table, etag=etag)
    stored_columns, stored_custom = spec.split_storage(
        {k: v for k, v in doc.items() if k in spec.writable}
    )
    # Hook mutations bypass the write model: coerce them with the create
    # semantics (issue #277), so garbage is a 400 naming the field.
    stored_columns = coerce_column_values(
        entity_key, spec, stored_columns, column_types=column_types
    )
    stored_custom = spec.fixed_defaults | stored_custom
    await drop_gone_link_defaults(engine, compiled, [stored_custom])
    check_custom_values(entity_key, spec, stored_custom)
    row_values: dict[str, Any] = {
        "name": name,
        "owner_id": engine.user_id,
        "created_by": engine.user_id,
        "modified_by": engine.user_id,
    }
    for field_name in spec.column_fields:
        if field_name in stored_columns:
            row_values[field_name] = _bind_value(stored_columns[field_name])
    row_values["custom"] = json.dumps(stored_custom, default=_json_default)
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, schema, table)
    try:
        created = await upsert(
            engine.tx.connection, entity_table(bundle), row_values, conflict=["tenant_id"]
        )
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    if created is not None:
        document_id = UUID(str(created["id"]))
        await hooks.dispatch(entity_key, "after_insert", doc, ctx, controller=controller)
        if ctx.document_id is None:
            ctx.document_id = document_id
        changed = {k: v for k, v in doc.items() if k in spec.writable or k == "name"}
        await _flush_hook_side_effects(
            engine,
            ctx,
            entity_key=entity_key,
            document_id=document_id,
            action="created",
            changed=changed,
            version=int(created["version"]),
        )
        return document_id
    # A concurrent first read won the race: return the winner's row.
    winner = await engine.tx.connection.fetchrow(
        f"SELECT id FROM {_qualified(bundle)} WHERE tenant_id = $1 AND deleted_at IS NULL LIMIT 1",
        engine.tenant_id,
    )
    if winner is None:  # pragma: no cover - defensive; DELETE is blocked
        raise errors.IntegrationError(
            f"singleton entity {entity_key} has no document for this tenant"
        )
    return UUID(str(winner["id"]))


async def load_settings_snapshot(engine: EngineHandle, entity_key: str) -> Any:
    """Load the tenant's frozen settings snapshot without creating the row.

    The snapshot overlays the stored row on the compiled defaults; a
    tenant without a document reads the defaults. Read permission and
    record rules apply exactly as in :func:`read_document`.
    """
    compiled, etag = await _require_singleton(engine, entity_key)
    model = get_settings_model(str(engine.tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    row = await engine.tx.connection.fetchrow(
        f"SELECT id FROM {_qualified(bundle)} WHERE tenant_id = $1 AND deleted_at IS NULL LIMIT 1",
        engine.tenant_id,
    )
    if row is None:
        return snapshot_from_stored(model, compiled, {})
    document = await read_document(engine, entity_key, UUID(str(row["id"])))
    return snapshot_from_stored(model, compiled, document)


async def _drop_gone_row_defaults(
    engine: EngineHandle,
    field_name: str,
    child: CompiledRequest,
    rows: list[dict[str, Any]],
) -> None:
    """:func:`drop_gone_link_defaults` for the rows of one table, which may then lack a value."""
    dropped = await drop_gone_link_defaults(engine, child.entity, rows)
    for index, row in enumerate(rows):
        with _naming_row(field_name, index):
            refuse_empty(
                child.spec,
                {name for name in dropped & child.spec.required if row.get(name) is None},
            )


# ---------------------------------------------------------------------------
# Create (§11)
# ---------------------------------------------------------------------------
def provided_fields(values: Mapping[str, Any]) -> frozenset[str]:
    """The fields a new document was given a value for."""
    return frozenset(name for name, value in values.items() if value is not None and value != "")


@dataclass(frozen=True)
class NewValues:
    """The validated values of a new document."""

    #: The document's own fields, defaults included, without its tables.
    fields: dict[str, Any]
    #: The fields the caller empties, tables included.
    emptied: frozenset[str]
    #: The rows of each table that was sent.
    children: dict[str, tuple[CompiledRequest, list[tuple[UUID | None, dict[str, Any]]]]]

    def new_rows(self) -> dict[str, tuple[Mapping[str, Any], ...]]:
        """The rows as hooks see them: copies, because they are stored as they are."""
        return {
            name: tuple(MappingProxyType(copy.deepcopy(row)) for _, row in rows)
            for name, (_, rows) in self.children.items()
        }


async def prepare_new_values(
    engine: EngineHandle,
    *,
    entity_key: str,
    compiled: CompiledEntity,
    spec: WriteSpec,
    values: Mapping[str, Any],
) -> NewValues:
    """What a new document holds before its hooks run.

    Creating a document and checking one without a write share this, so the
    check never refuses what a create accepts, or the other way round.
    """
    own = {key: value for key, value in values.items() if key not in spec.writable_child_targets}
    validated = validate_write_values(entity_key, spec, own)
    emptied = emptied_fields(spec, values)
    validated |= empty_values(spec, emptied_fields(spec, own))
    await validate_kernel_document(
        entity_key, validated, services=engine.services, features=engine.features
    )
    user_rows = await engine.permissions.for_user_permissions(
        engine.tx.connection, tenant_id=engine.tenant_id, user_id=engine.user_id
    )
    if user_rows:
        # Empty link fields take the caller's default permitted value (#92).
        user_permission_link_defaults(compiled, validated, rows=user_rows)
    dropped = await drop_gone_link_defaults(engine, compiled, [validated])
    # A column that always holds a value is checked after the hooks, which may fill it.
    refuse_empty(
        spec,
        {name for name in dropped & spec.required - spec.not_null if validated.get(name) is None},
    )
    await _validate_link_values(engine, entity_key=entity_key, compiled=compiled, values=validated)
    children = await _prepare_child_rows(
        engine,
        entity_key=entity_key,
        parent_spec=spec,
        raw={key: value for key, value in values.items() if key in spec.writable_child_targets},
        partial=False,
    )
    for field_name, (child, rows) in children.items():
        await _drop_gone_row_defaults(engine, field_name, child, [row for _, row in rows])
        for index, (_, row) in enumerate(rows):
            with _naming_row(field_name, index):
                await _validate_link_values(
                    engine,
                    entity_key=child.entity.key,
                    compiled=child.entity,
                    values=row,
                )
    await check_line_links(engine, spec=spec, values=validated, children=children)
    return NewValues(validated, emptied, children)


async def create_document(
    engine: EngineHandle,
    entity_key: str,
    values: dict[str, Any],
    *,
    hook_ctx: RequestHookContext | None = None,
) -> dict[str, Any]:
    """Run the §11 create lifecycle and return the stored flat document."""
    _check_entity_key(entity_key)
    _reject_workflow_state_write(entity_key, values)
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
    reject_ledger_write(entity_key, compiled, action="create")
    _require_parent_entity(bundle, entity_key, "create")
    levels = _field_levels(compiled)
    _reject_unwritable_fields(
        entity_key,
        values,
        writable=set(
            fillable_fields(grants, roles=engine.roles, entity_key=entity_key, fields=levels)
        ),
        known={name for name, _ in levels},
    )
    new = await prepare_new_values(
        engine, entity_key=entity_key, compiled=compiled, spec=spec, values=values
    )
    validated, prepared_children = new.fields, new.children
    columns, custom = spec.split_storage(validated)

    rule = compiled.naming if isinstance(compiled.naming, dict) else {}
    series = rule.get("series")
    if not isinstance(series, str) or not series:
        raise errors.IntegrationError(f"Entity {entity_key!r} has no naming series in v0")

    doc: dict[str, Any] = {"docstatus": 0, **columns, **custom}
    workflow = compiled.workflow
    initial_state: str | None = None
    if isinstance(workflow, dict) and workflow:
        raw_initial = workflow.get("initial_state")
        if isinstance(raw_initial, str) and raw_initial:
            initial_state = raw_initial
    if initial_state is not None:
        doc["workflow_state"] = initial_state
    ctx = hook_ctx or RequestHookContext(
        tenant_id=engine.tenant_id, user_id=engine.user_id, engine=engine
    )
    # Blank/null is the UI's "untouched" form value: country-pack defaults
    # may fill it exactly as if the client had omitted the field.
    ctx.provided_fields = provided_fields(values)
    ctx.emptied_fields = new.emptied
    ctx.sent_fields = frozenset(values)
    ctx.new_rows = new.new_rows()
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, "before_validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "lock_sources", None, ctx)
    await hooks.dispatch(entity_key, "before_insert", doc, ctx, controller=controller)
    # Not before the hooks: one of them may fill what was left empty.
    refuse_empty(spec, still_empty(spec, doc, spec.writable))
    if "name" in doc:
        raise errors.ValidationError(
            f"A hook or controller of {entity_key} set the name of a new document;"
            " names come from the naming series",
            field_errors=[{"field": "name", "message": "comes from the naming series"}],
        )

    column_types = await _column_types(engine.tx.connection, schema, table, etag=etag)
    stored_columns, stored_custom = spec.split_storage(
        {k: v for k, v in doc.items() if k in spec.writable}
    )
    # Hook mutations bypass the write model: coerce them with the create
    # semantics (issue #277), so garbage is a 400 naming the field.
    stored_columns = coerce_column_values(
        entity_key, spec, stored_columns, column_types=column_types
    )
    stored_custom = spec.fixed_defaults | stored_custom
    await drop_gone_link_defaults(engine, compiled, [stored_custom])
    check_custom_values(entity_key, spec, stored_custom)
    # Last before the insert: a gap-free number locks its series until the
    # commit, so whatever a hook locks must be locked by now (issue #456).
    doc["name"] = await naming.allocate_name(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        series=series,
        fields=validated,
        gap_free=bool(rule.get("gap_free", False)),
    )
    insert_values: dict[str, Any] = {
        "name": doc["name"],
        "owner_id": engine.user_id,
        "created_by": engine.user_id,
        "modified_by": engine.user_id,
    }
    for name in spec.column_fields:
        if name in stored_columns:
            insert_values[name] = _bind_value(stored_columns[name])
    insert_values["custom"] = json.dumps(stored_custom, default=_json_default)
    if initial_state is not None:
        insert_values["workflow_state"] = initial_state
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, schema, table)
    try:
        row = await insert(engine.tx.connection, entity_table(bundle), insert_values)
    except asyncpg.PostgresError as exc:
        reraise_db_error(entity_key, exc, unique_columns=unique_columns, field_names=field_names)
    document_id = UUID(str(row["id"]))
    for field_name, (child_bundle, rows) in prepared_children.items():
        await _insert_child_rows(
            engine,
            bundle=child_bundle,
            parent_id=document_id,
            parent_field=field_name,
            rows=rows,
        )
    if spec.attachment_fields:
        # Bind claimed uploads to the new document (§20); misuse (another
        # tenant's id, an attached row) fails the whole write (400/404).
        claims = parse_attachment_claims(validated, set(spec.attachment_fields), spec.field_types)
        await claim_attachment_fields(
            engine, entity_key=entity_key, document_id=document_id, claims=claims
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
        version=int(row["version"]),
    )
    return await read_document(engine, entity_key, document_id)


# ---------------------------------------------------------------------------
# Update (PATCH with optimistic locking)
# ---------------------------------------------------------------------------
def _changed_values(values: Mapping[str, Any], stored: Mapping[str, Any]) -> dict[str, Any]:
    """The values that differ from the stored row (read as text)."""
    return {
        name: value
        for name, value in values.items()
        if value is None or name not in stored or str(value) != str(stored[name])
    }


async def patch_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any]:
    """Run the update lifecycle; 409 on stale ``version``, 404 when missing."""
    if "version" not in body:
        raise errors.ValidationError(
            f"PATCH {entity_key} requires the current 'version'",
            field_errors=[
                {"field": "version", "code": "required", "message": "this field is required"}
            ],
            code="required",
        )
    expected = body["version"]
    if isinstance(expected, bool) or not isinstance(expected, int):
        raise errors.ValidationError(
            f"PATCH {entity_key} needs an integer 'version'",
            field_errors=[{"field": "version", "code": "invalid", "message": "must be an integer"}],
            code="invalid",
        )
    _check_entity_key(entity_key)
    _reject_workflow_state_write(entity_key, body)
    compiled, etag = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(
        grants, engine=engine, entity_key=entity_key, right="write", document_id=document_id
    )
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    reject_ledger_write(entity_key, compiled, action="patch")
    _require_parent_entity(bundle, entity_key, "patch")
    current = await read_document(engine, entity_key, document_id)
    await _ensure_action_allowed(engine, grants, bundle, document_id, "write")
    _workflow_edit_check(
        entity_key,
        compiled,
        current,
        body,
        roles=engine.roles,
        for_account=engine.account is not None,
    )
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
            f" (current version: {current['version']})",
            code="stale_version",
        )
        conflict.details["current_version"] = int(current["version"])
        raise conflict

    # Before the values are checked: who may not write a field may not empty it
    # either, and hears nothing else about it.
    levels = _field_levels(compiled)
    writable = await writable_names(engine, grants, compiled, document_id)
    _reject_unwritable_fields(
        entity_key,
        {key: value for key, value in body.items() if key != "version"},
        writable=writable,
        known={name for name, _ in levels},
    )
    parent_body = {
        key: value for key, value in body.items() if key not in spec.writable_child_targets
    }
    validated = validate_write_values(
        entity_key, spec, parent_body, exclude={"version"}, partial=True
    )
    child_raw = {key: value for key, value in body.items() if key in spec.writable_child_targets}
    shared = await share_allows(
        engine.permissions,
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
        right="write",
        document_id=document_id,
    )
    prepared_children = await _prepare_child_rows(
        engine,
        entity_key=entity_key,
        parent_spec=spec,
        raw=child_raw,
        partial=True,
        shared=shared,
    )
    emptied = emptied_fields(spec, body)
    validated |= empty_values(spec, emptied)
    if not validated and not prepared_children:
        raise errors.ValidationError(
            f"PATCH {entity_key} carries no changes",
            field_errors=[
                {
                    "field": "body",
                    "code": "required",
                    "message": "at least one writable field is required",
                }
            ],
            code="required",
        )
    attachment_claims: dict[str, list[str]] = {}
    if spec.attachment_fields:
        # Explicit null clears the field; omitted fields stay untouched.
        attachment_claims = parse_attachment_claims(
            validated, set(spec.attachment_fields), spec.field_types
        )
        for field_name in emptied & set(spec.attachment_fields):
            attachment_claims[field_name] = []
    await _validate_link_values(
        engine,
        entity_key=entity_key,
        compiled=compiled,
        values=validated,
        existing=current,
        emptied=emptied,
    )
    for field_name, (child_bundle, rows) in prepared_children.items():
        # Only rows that are new: a stored link is the document's own.
        await _drop_gone_row_defaults(
            engine,
            field_name,
            child_bundle,
            [values for row_id, values in rows if row_id is None],
        )
        child_existing = await _child_link_existing(
            engine, child_bundle=child_bundle, parent_id=document_id, parent_field=field_name
        )
        for index, (row_id, row_values) in enumerate(rows):
            stored = child_existing.get(row_id) if row_id is not None else None
            with _naming_row(field_name, index):
                await _validate_link_values(
                    engine,
                    entity_key=child_bundle.entity.key,
                    compiled=child_bundle.entity,
                    # Somebody given the document may send its rows back, though
                    # the items they name are not open to them: only new links count.
                    values=_changed_values(row_values, stored or {}) if shared else row_values,
                    existing=stored,
                )
    await check_line_links(
        engine, spec=spec, values=validated, children=prepared_children, current=current
    )
    columns, custom = spec.split_storage(validated)
    doc = {**current, **columns, **custom}
    await validate_kernel_document(
        entity_key, doc, services=engine.services, features=engine.features
    )
    ctx = RequestHookContext(
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        engine=engine,
        document_id=document_id,
        emptied_fields=emptied,
        sent_fields=frozenset(body) - {"version"},
    )
    controller = _build_controller(
        engine.registries, entity_key, doc, features=engine.features, services=engine.services
    )
    hooks = engine.registries.hooks
    await hooks.dispatch(entity_key, "before_validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "validate", doc, ctx, controller=controller)
    await hooks.dispatch(entity_key, "before_update", doc, ctx, controller=controller)
    # Not before the hooks: one of them may fill what was emptied.
    refuse_empty(spec, still_empty(spec, doc, emptied))

    stored_columns, stored_custom = spec.split_storage(
        {k: v for k, v in doc.items() if k in spec.writable}
    )
    # The merged document carries read-serialized strings for unchanged
    # columns; coerce them back with the same Pydantic semantics create
    # uses (issue #277). Unparseable values are a 400 naming the field;
    # the ``DataError`` net in :func:`reraise_db_error` keeps any residual
    # encoding failure a 400 as well.
    column_types = await _column_types(engine.tx.connection, schema, table, etag=etag)
    stored_columns = coerce_column_values(
        entity_key, spec, stored_columns, column_types=column_types
    )
    check_custom_values(entity_key, spec, stored_custom)
    changes: dict[str, Any] = {
        name: _bind_value(stored_columns[name])
        for name in spec.column_fields
        if name in stored_columns
    }
    changes.update(
        **_custom_changes(stored_custom, current),
        modified_by=engine.user_id,
        modified_at=NOW,
        version=Increment(1),
    )
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(engine.tx.connection, schema, table)
    try:
        updated = await update(
            engine.tx.connection,
            entity_table(bundle),
            document_id,
            changes,
            where={"version": expected, "deleted_at": None},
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
            shared=shared,
        )
    if attachment_claims:
        # Claim new uploads, soft-delete ids removed from each field (§20).
        await sync_attachment_fields(
            engine,
            entity_key=entity_key,
            document_id=document_id,
            claims=attachment_claims,
            attachment_fields=set(spec.attachment_fields),
            field_types=spec.field_types,
        )

    await hooks.dispatch(entity_key, "after_update", doc, ctx, controller=controller)
    changed = {**columns, **custom}
    for field_name, (_, rows) in prepared_children.items():
        changed[field_name] = [values for _, values in rows]
    document = await read_document(engine, entity_key, document_id)
    # A hook may have filled an emptied field: the event says what is stored.
    changed |= {name: document[name] for name in emptied if name in document}
    await _flush_hook_side_effects(
        engine,
        ctx,
        entity_key=entity_key,
        document_id=document_id,
        action="updated",
        changed=changed,
        version=int(updated["version"]),
    )
    return document
