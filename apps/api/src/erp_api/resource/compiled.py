"""Per-request compiled metadata, permissions and hook glue."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from erp_core import errors
from erp_core.controllers import Controller
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.filters import compile_filter, compile_to_sql
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.permissions import (
    PermissionBundle,
    PermissionStore,
    forbidden,
    readable_fields,
    record_filter,
)

from erp_api.models import READABLE_STANDARD_FIELDS, WriteSpec, get_write_spec
from erp_api.registries import EngineRegistries
from erp_api.resource.common import (
    CHILD_LINK_COLUMNS,
    _check_entity_key,
    _check_identifier,
    _filter_fields,
    _json_default,
    _jsonable,
    _offset_placeholders,
    _split_table,
)

if TYPE_CHECKING:
    from erp_api.resource.write import RequestHookContext


@dataclass
class EngineHandle:
    """What nested engine calls need: transaction, registries, actor."""

    tx: TransactionContext
    registries: EngineRegistries
    tenant_id: UUID
    user_id: UUID
    roles: tuple[str, ...] = ()
    permissions: PermissionStore = field(default_factory=PermissionStore)


# ---------------------------------------------------------------------------
# Compiled metadata + write spec per request
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompiledRequest:
    entity: CompiledEntity
    etag: str
    spec: WriteSpec
    schema: str
    table: str


async def _compiled_request(
    tx: TransactionContext, ctx: CurrentContext, entity_key: str
) -> CompiledRequest:
    # Metadata only: callers enforce per-right grants through
    # ``_ensure_any_grant`` / ``can`` (issue #26).
    _check_entity_key(entity_key)
    tenant_id = UUID(ctx.tenant_id)
    try:
        compiled, etag = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)
    except errors.NotFound:
        raise errors.NotFound(f"Unknown entity {entity_key!r}") from None
    spec = get_write_spec(ctx.tenant_id, entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    return CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)


def _qualified(compiled: CompiledRequest) -> str:
    return f'"{compiled.schema}"."{compiled.table}"'


# ---------------------------------------------------------------------------
# Permissions (issue #26, ``ARCHITECTURE.md`` §15)
# ---------------------------------------------------------------------------
async def _bundle_for(engine: EngineHandle, entity_key: str) -> PermissionBundle:
    """Load the effective grant bundle through the request cache."""
    return await engine.permissions.for_entity(
        engine.tx.connection, tenant_id=engine.tenant_id, entity_key=entity_key
    )


def _ensure_any_grant(
    bundle: PermissionBundle, *, engine: EngineHandle, entity_key: str, right: str
) -> None:
    """Raise 403 unless some caller role grants ``right`` (owner-blind).

    Row visibility (record rules, ``if_owner``) is enforced by the query
    layer, which reads hidden rows as 404: this gate only checks that the
    caller holds the right at all.
    """
    wanted = set(engine.roles)
    if not any(row.role in wanted and right in row.rights for row in bundle.permissions):
        raise forbidden(entity_key, right)


def _record_clause(
    engine: EngineHandle,
    bundle: PermissionBundle,
    spec: WriteSpec,
    entity_key: str,
    right: str,
    *,
    offset: int,
    table_alias: str | None = None,
) -> tuple[str | None, list[Any]]:
    """Compile the record filter to SQL (``(clause, params)`` or ``None``).

    ``offset`` is added to the filter's 1-based ``$n`` placeholders, matching
    the ``_offset_placeholders`` convention used for user filters.
    ``table_alias`` renders the clause against a joined table (issue #25).
    """
    node = record_filter(
        bundle,
        roles=engine.roles,
        user_id=str(engine.user_id),
        tenant_id=str(engine.tenant_id),
        entity_key=entity_key,
        right=right,
    )
    if node is None:
        return None, []
    predicate = compile_filter(node, fields=_filter_fields(spec, table_alias=table_alias))
    if predicate is None:
        return None, []
    sql, bound = compile_to_sql(predicate)
    return f"({_offset_placeholders(sql, offset)})", list(bound.values())


def _field_levels(compiled: CompiledEntity) -> list[tuple[str, int]]:
    """Entity field names with their metadata permlevels."""
    return [(item.name, item.permlevel) for item in compiled.fields]


def _readable_names(
    bundle: PermissionBundle,
    *,
    engine: EngineHandle,
    entity_key: str,
    spec: WriteSpec,
    compiled: CompiledEntity,
) -> set[str]:
    del spec  # levels come from compiled metadata, not the write spec.
    return set(
        readable_fields(
            bundle, roles=engine.roles, entity_key=entity_key, fields=_field_levels(compiled)
        )
    )


def _strip_unreadable(document: dict[str, Any], *, readable: set[str]) -> dict[str, Any]:
    """Omit entity fields above the caller's permlevel (standard kept)."""
    return {
        key: value
        for key, value in document.items()
        if key in READABLE_STANDARD_FIELDS or key in readable
    }


def _reject_unwritable_fields(
    entity_key: str, body: Mapping[str, Any], *, writable: set[str], known: set[str]
) -> None:
    """Raise 400 for entity fields above the caller's permlevel."""
    denied = sorted(key for key in body if key in known and key not in writable)
    if denied:
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(denied)} field(s) not writable for your roles",
            field_errors=[
                {"field": key, "message": f"field {key!r} is not writable for your roles"}
                for key in denied
            ],
        )


def _build_controller(
    registries: EngineRegistries, entity_key: str, doc: dict[str, Any]
) -> Controller | None:
    controller_cls = registries.controllers.get(entity_key)
    if controller_cls is None:
        return None
    controller: Controller = controller_cls(doc)
    return controller


# ---------------------------------------------------------------------------
# Outbox + audit writes (same transaction)
# ---------------------------------------------------------------------------
async def _insert_outbox(
    tx: TransactionContext,
    *,
    tenant_id: UUID,
    event_type: str,
    entity_key: str,
    document_id: UUID,
    payload: dict[str, Any],
) -> None:
    await tx.connection.execute(
        "INSERT INTO events.outbox (tenant_id, event_type, entity_key, document_id, payload)"
        " VALUES ($1, $2, $3, $4, $5::jsonb)",
        tenant_id,
        event_type,
        entity_key,
        document_id,
        json.dumps(payload, default=_json_default),
    )


async def _flush_hook_side_effects(
    engine: EngineHandle,
    hook_ctx: RequestHookContext,
    *,
    entity_key: str,
    document_id: UUID,
    action: str,
    changed: dict[str, Any],
    docstatus: int = 0,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Write the lifecycle outbox row plus staged hook events (§11, §13.1)."""
    payload = {
        "values": {key: _jsonable(value) for key, value in changed.items()},
        "docstatus": docstatus,
        "actor": str(engine.user_id),
    }
    if extra:
        payload.update(dict(extra))
    await _insert_outbox(
        engine.tx,
        tenant_id=engine.tenant_id,
        event_type=f"{entity_key}.{action}",
        entity_key=entity_key,
        document_id=document_id,
        payload=payload,
    )
    for staged in hook_ctx.staged_events:
        await _insert_outbox(
            engine.tx,
            tenant_id=engine.tenant_id,
            event_type=str(staged["event_type"]),
            entity_key=entity_key,
            document_id=document_id,
            payload=dict(staged["payload"]),
        )
    for reason in hook_ctx.escalations:
        await engine.tx.connection.execute(
            "INSERT INTO audit.change_log (tenant_id, entity, document_id, action, diff, actor)"
            " VALUES ($1, $2, $3, 'sudo', $4::jsonb, $5)",
            engine.tenant_id,
            entity_key,
            document_id,
            json.dumps({"reason": reason}, default=_json_default),
            engine.user_id,
        )


async def _read_spec(
    tx: TransactionContext, tenant_id: UUID, entity_key: str
) -> tuple[CompiledRequest, str]:
    """Compile metadata and return the request bundle plus SELECT column list."""
    _check_entity_key(entity_key)
    compiled, etag = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)
    spec = get_write_spec(str(tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    columns = [
        "custom",
        *(name for name in READABLE_STANDARD_FIELDS if name != "deleted_at"),
        *spec.column_fields,
        # Child link columns keep child rows joinable; required for the
        # query-builder reports (§6.2, issue #24).
        *(CHILD_LINK_COLUMNS if spec.is_child else ()),
    ]
    select_list = ", ".join(
        f'"{_check_identifier("column", name)}"' for name in dict.fromkeys(columns)
    )
    return bundle, select_list
