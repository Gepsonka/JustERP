"""Generic resource API v0 (issue #10, ``ARCHITECTURE.md`` §12).

One set of endpoints serves every entity from its compiled metadata, for
``core.Company`` first and every later entity unchanged:

- ``GET /api/v1/resource/{entity}`` — keyset-paginated list with filter DSL
- ``POST /api/v1/resource/{entity}`` — create (201)
- ``GET /api/v1/resource/{entity}/{id}`` — read one
- ``PATCH /api/v1/resource/{entity}/{id}`` — optimistic-locking update

Writes run the §11 lifecycle (defaults, naming, ``before_validate`` /
``validate`` / ``before_insert`` / INSERT / ``after_insert`` and the update
counterpart) through the controller and hook registries, with the audit
trigger and one outbox row in the same transaction. SQL identifiers come
only from compiled metadata and are validated; every value is a bound
parameter. Soft-deleted rows (``deleted_at``) are never visible.

Permission enforcement (issue #26, ``ARCHITECTURE.md`` §15): every route
needs an authenticated tenant member (transaction dependency) plus a role
grant for the entity and right (403 otherwise, naming only entity and
right). Record rules AND into every query — a row hidden by a rule reads
as 404, never 403 — responses omit fields above the caller's permlevel,
and writes to such fields are 400.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, NoReturn, cast
from uuid import UUID

import asyncpg
from erp_core import errors, naming
from erp_core.controllers import Controller
from erp_core.db import EngineConnection
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.filters import FieldType, FilterField, compile_filter, compile_to_sql
from erp_core.hooks import HookContext, HookEvent
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.permissions import (
    PermissionBundle,
    PermissionStore,
    can,
    forbidden,
    readable_fields,
    record_filter,
    writable_fields,
)
from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import ValidationError as PydanticValidationError

from erp_api.models import (
    READABLE_STANDARD_FIELDS,
    WriteSpec,
    get_write_spec,
    serialize_document,
)
from erp_api.registries import EngineRegistries, get_engine_registries

router = APIRouter(prefix="/api/v1/resource", tags=["resource"])

logger = logging.getLogger(__name__)

_IDENTIFIER: re.Pattern[str] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENTITY_KEY: re.Pattern[str] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")
_FILTERABLE_TYPES: dict[str, FieldType] = {
    "data": "text",
    "text": "text",
    "long_text": "text",
    "rich_text": "text",
    "select": "text",
    "attachment": "text",
    "image": "text",
    "int": "int",
    "decimal": "decimal",
    "currency": "decimal",
    "percent": "decimal",
    "quantity": "decimal",
    "check": "boolean",
    "date": "date",
    "datetime": "datetime",
    "time": "time",
    "link": "uuid",
}
_SORTABLE_STANDARD: dict[str, FieldType] = {
    "id": "uuid",
    "name": "text",
    "docstatus": "int",
    "created_at": "datetime",
    "modified_at": "datetime",
    "version": "int",
}

#: Sortable structural columns on child entities (§6.2): ``idx`` keeps
#: child-row reports in document order without joining the parent.
_CHILD_SORTABLE: dict[str, FieldType] = {
    "parent_id": "uuid",
    "parent_field": "text",
    "idx": "int",
}
_LIST_LIMIT_DEFAULT = 20
_LIST_LIMIT_MAX = 200

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _check_identifier(kind: str, value: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.match(value) is None:
        raise errors.IntegrationError(f"Invalid SQL identifier for {kind}: {value!r}")
    return value


def _check_entity_key(entity_key: str) -> str:
    if not isinstance(entity_key, str) or _ENTITY_KEY.match(entity_key) is None:
        raise errors.NotFound(f"Unknown entity {entity_key!r}")
    return entity_key


def _split_table(table: str) -> tuple[str, str]:
    schema, dot, name = table.partition(".")
    if not dot or not schema or not name:
        raise errors.IntegrationError(f"Invalid entity table {table!r}: expected 'schema.table'")
    return _check_identifier("schema", schema), _check_identifier("table", name)


def _json_default(value: Any) -> str:
    if isinstance(value, UUID | datetime | date | time | Decimal):
        return str(value)
    raise TypeError(f"Value of type {type(value).__name__} is not JSON serializable")


def _parse_json_object(raw: str, *, what: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise errors.ValidationError(
            f"Invalid {what}: not valid JSON ({exc.msg})",
            field_errors=[{"field": what, "message": f"not valid JSON: {exc.msg}"}],
        ) from exc
    if not isinstance(parsed, dict):
        raise errors.ValidationError(
            f"Invalid {what}: must be a JSON object",
            field_errors=[{"field": what, "message": "must be a JSON object"}],
        )
    return parsed


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        parsed = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise errors.ValidationError(
            "Request body must be a JSON object",
            field_errors=[{"field": "body", "message": "request body must be a JSON object"}],
        ) from exc
    if not isinstance(parsed, dict):
        raise errors.ValidationError(
            "Request body must be a JSON object",
            field_errors=[{"field": "body", "message": "request body must be a JSON object"}],
        )
    return parsed


def _field_errors_from_pydantic(exc: PydanticValidationError) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []
    for item in exc.errors(include_url=False):
        loc = ".".join(str(part) for part in item["loc"]) or "body"
        problems.append({"field": loc, "message": item["msg"]})
    return problems


# ---------------------------------------------------------------------------
# Database-error mapping: client-caused SQL failures are 400/409, never 500
# ---------------------------------------------------------------------------


async def _unique_index_columns(
    connection: Any, schema: str, table: str
) -> dict[str, list[str | None]]:
    """Map unique index name → indexed columns for one table (``pg_index``).

    ``pg_index`` (not ``pg_constraint``) covers bare unique indexes such as
    the partial ``lower(email)`` index, whose expression columns surface as
    ``None``. Queried before the write: after a violation the transaction
    is aborted and no further SQL is possible.
    """
    rows = await connection.fetch(
        "SELECT i.relname AS index_name,"
        " array_agg(a.attname ORDER BY u.ord) AS columns"
        " FROM pg_index x"
        " JOIN pg_class i ON i.oid = x.indexrelid"
        " JOIN pg_class t ON t.oid = x.indrelid"
        " JOIN pg_namespace n ON n.oid = t.relnamespace"
        " LEFT JOIN LATERAL unnest(x.indkey) WITH ORDINALITY AS u(attnum, ord) ON true"
        " LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = u.attnum"
        " WHERE n.nspname = $1 AND t.relname = $2 AND x.indisunique"
        " GROUP BY i.relname",
        schema,
        table,
    )
    return {str(row["index_name"]): list(row["columns"]) for row in rows}


def _duplicate_field(
    constraint: str, columns: list[str | None], field_names: set[str]
) -> str | None:
    """Name the single field behind a unique violation, if it is tellable.

    Prefers the catalog columns (minus the tenant discriminator); for
    expression indexes (``lower(email)``) whose columns are opaque, falls
    back to the trailing ``..._<field>`` token of conventional index names
    such as ``uq_customer_tenant_id_email``. Anything else is generic.
    """
    known = [name for name in columns if name in field_names and name != "tenant_id"]
    if len(known) == 1:
        return known[0]
    stem = constraint
    for prefix in ("uq_", "unique_", "uidx_"):
        if stem.startswith(prefix):
            stem = stem[len(prefix) :]
            break
    for suffix in ("_key", "_idx", "_index"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    parts = [part for part in stem.split("_") if part and part not in {"tenant", "id"}]
    for width in range(len(parts), 0, -1):
        candidate = "_".join(parts[-width:])
        if candidate in field_names:
            return candidate
    return None


def unique_conflict_error(
    entity_key: str,
    constraint: str,
    columns: list[str | None],
    field_names: set[str],
) -> errors.ConflictError:
    """Build the 409 for a unique violation (pure: unit-testable)."""
    field = _duplicate_field(constraint, columns, field_names)
    if field is None:
        title = f"Duplicate {entity_key}: a record with these values already exists"
    else:
        title = f"Duplicate {entity_key}: {field} already exists"
    conflict = errors.ConflictError(
        title,
        field_errors=(
            [{"field": field, "code": "duplicate", "message": "already exists"}]
            if field is not None
            else []
        ),
    )
    conflict.details["constraint"] = constraint
    if field is not None:
        conflict.details["field"] = field
    return conflict


def data_violation_error(entity_key: str, *, column: str | None) -> errors.ValidationError:
    """Build the 400 for a database data-rule violation (pure: unit-testable)."""
    if column is not None:
        message = f"Invalid {entity_key} value for {column!r}: rejected by the database"
        problems = [{"field": column, "message": "rejected by the database"}]
    else:
        message = f"Invalid {entity_key} values: rejected by the database"
        problems = [{"field": "body", "message": "rejected by the database"}]
    return errors.ValidationError(message, field_errors=problems)


def reraise_db_error(
    entity_key: str,
    exc: BaseException,
    *,
    unique_columns: dict[str, list[str | None]],
    field_names: set[str],
) -> NoReturn:
    """Map a client-caused database error to 409/400; re-raise the rest.

    The full error is logged server-side; responses carry only the safe
    summary (no SQL, table internals, or parameter values).
    """
    constraint = getattr(exc, "constraint_name", None) or "unknown"
    if isinstance(exc, asyncpg.UniqueViolationError):
        logger.warning("Unique violation on %s (%s): %s", entity_key, constraint, exc)
        raise unique_conflict_error(
            entity_key, str(constraint), unique_columns.get(str(constraint), []), field_names
        ) from exc
    if isinstance(
        exc,
        (
            asyncpg.CheckViolationError,
            asyncpg.NotNullViolationError,
            asyncpg.StringDataRightTruncationError,
            asyncpg.NumericValueOutOfRangeError,
            asyncpg.ForeignKeyViolationError,
            asyncpg.RaiseError,
        ),
    ):
        logger.warning("Data violation on %s (%s): %s", entity_key, constraint, exc)
        column = getattr(exc, "column_name", None)
        raise data_violation_error(
            entity_key, column=str(column) if column is not None else None
        ) from exc
    raise exc


def validate_write_values(
    entity_key: str,
    spec: WriteSpec,
    body: dict[str, Any],
    *,
    exclude: set[str] | frozenset[str] = frozenset(),
    partial: bool = False,
) -> dict[str, Any]:
    """Validate a write body against the generated model (§7, §11 step 5).

    Unknown fields are rejected, read-only fields (standard columns and
    ``read_only`` metadata) fail with a read-only error, and everything else
    goes through the generated Pydantic model. ``exclude`` drops keys the
    caller handles itself (the ``version`` guard on PATCH). ``partial``
    validates only the fields present in ``body`` so PATCH can send the
    changed fields without resending required ones.
    """
    model = spec.partial_model if partial else spec.model
    unknown = sorted(k for k in body if k not in spec.writable and k not in spec.read_only)
    denied = sorted(k for k in body if k in spec.read_only and k not in exclude)
    problems = [{"field": k, "message": f"unknown field {k!r}"} for k in unknown]
    problems += [{"field": k, "message": f"field {k!r} is read-only"} for k in denied]
    if problems:
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(problems)} field problem(s)",
            field_errors=problems,
        )
    candidate = {k: v for k, v in body.items() if k in spec.writable}
    try:
        validated = model.model_validate(candidate)
    except PydanticValidationError as exc:
        problems = _field_errors_from_pydantic(exc)
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(problems)} field problem(s)",
            field_errors=problems,
        ) from exc
    dumped: dict[str, Any] = validated.model_dump(mode="python", exclude_none=partial)
    return dumped


# ---------------------------------------------------------------------------
# Hook context: the transaction-scoped world hooks observe (issue #5 contract)
# ---------------------------------------------------------------------------


@dataclass
class EngineHandle:
    """What nested engine calls need: transaction, registries, actor."""

    tx: TransactionContext
    registries: EngineRegistries
    tenant_id: UUID
    user_id: UUID
    roles: tuple[str, ...] = ()
    permissions: PermissionStore = field(default_factory=PermissionStore)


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
) -> tuple[str | None, list[Any]]:
    """Compile the record filter to SQL (``(clause, params)`` or ``None``).

    ``offset`` is added to the filter's 1-based ``$n`` placeholders, matching
    the ``_offset_placeholders`` convention used for user filters.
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
    predicate = compile_filter(node, fields=_filter_fields(spec))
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


def _bind_value(value: Any) -> Any:
    """Render mappings/sequences to JSON text for physical column binding."""
    if isinstance(value, dict | list):
        return json.dumps(value, default=_json_default)
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, UUID | datetime | date | time | Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def _row_to_document(row: Any) -> dict[str, Any]:
    record = dict(row)
    raw_custom = record.get("custom", {})
    custom: dict[str, Any] = {}
    if isinstance(raw_custom, dict):
        custom = raw_custom
    elif isinstance(raw_custom, str) and raw_custom:
        try:
            parsed = json.loads(raw_custom)
        except json.JSONDecodeError as exc:
            raise errors.IntegrationError("Stored custom fields are not valid JSON") from exc
        if isinstance(parsed, dict):
            custom = parsed
    return serialize_document(record, custom)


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


async def read_document(engine: EngineHandle, entity_key: str, document_id: UUID) -> dict[str, Any]:
    """Load one document; 403 without any read grant, 404 when hidden."""
    bundle, select_list = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await _bundle_for(engine, entity_key)
    _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    clause, extra = _record_clause(engine, grants, bundle.spec, entity_key, "read", offset=2)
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
    readable = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=bundle.spec, compiled=bundle.entity
    )
    if bundle.spec.is_child:
        readable |= set(CHILD_LINK_COLUMNS)
    document = _strip_unreadable(_row_to_document(row), readable=readable)
    return await _attach_child_tables(engine, bundle, document, readable=readable)


# ---------------------------------------------------------------------------
# Child tables (§6.2, issue #24)
# ---------------------------------------------------------------------------

#: Structural columns every child table carries. Always selected and
#: readable on child entities so child rows stay joinable in reports.
CHILD_LINK_COLUMNS: tuple[str, str, str] = ("parent_id", "parent_field", "idx")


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
    incoming position. Anything else unknown or unwritable is 400.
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
        try:
            validated_row = validate_write_values(child_key, child_spec, body, partial=partial)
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
        validated.append((row_id, validated_row))
    return validated


async def _prepare_child_rows(
    engine: EngineHandle,
    *,
    entity_key: str,
    parent_spec: WriteSpec,
    raw: dict[str, Any],
    partial: bool,
) -> dict[str, tuple[CompiledRequest, list[tuple[UUID | None, dict[str, Any]]]]]:
    """Validate incoming ``table`` payloads against each child entity (§7.2).

    Returns ``field name -> (child bundle, validated rows)`` for every
    table field present in the payload. Row columns keep the child
    entity's own permlevels: a row column the caller cannot write is 400,
    same as writing it through the parent field.
    """
    prepared: dict[str, tuple[CompiledRequest, list[tuple[UUID | None, dict[str, Any]]]]] = {}
    for field_name, child_key in parent_spec.child_targets.items():
        if field_name not in raw:
            continue
        child_bundle = await _child_request(engine, child_key)
        child_grants = await _bundle_for(engine, child_key)
        child_levels = _field_levels(child_bundle.entity)
        child_writable = set(
            writable_fields(
                child_grants, roles=engine.roles, entity_key=child_key, fields=child_levels
            )
        )
        rows = _validate_child_rows(
            entity_key,
            field_name,
            child_key=child_key,
            child_spec=child_bundle.spec,
            writable=child_writable,
            known={name for name, _ in child_levels},
            rows=raw[field_name],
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
    try:
        for offset, (_, values) in enumerate(rows):
            columns, custom = spec.split_storage(values)
            insert_columns = [
                "tenant_id",
                "parent_id",
                "parent_field",
                "idx",
                "owner_id",
                "created_by",
                "modified_by",
            ]
            insert_values: list[Any] = [
                engine.tenant_id,
                parent_id,
                parent_field,
                start_idx + offset,
                engine.user_id,
                engine.user_id,
                engine.user_id,
            ]
            for name in spec.column_fields:
                if name in columns:
                    insert_columns.append(name)
                    insert_values.append(_bind_value(columns[name]))
            insert_columns.append("custom")
            insert_values.append(json.dumps(custom, default=_json_default))
            placeholders = ", ".join(f"${index}" for index in range(1, len(insert_columns) + 1))
            quoted = ", ".join(f'"{_check_identifier("column", name)}"' for name in insert_columns)
            await engine.tx.connection.execute(
                f"INSERT INTO {_qualified(bundle)} ({quoted}) VALUES ({placeholders})",
                *insert_values,
            )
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
    query = (
        f"DELETE FROM {_qualified(bundle)}"
        " WHERE tenant_id = $1 AND parent_id = $2 AND deleted_at IS NULL"
    )
    params: list[Any] = [engine.tenant_id, parent_id]
    if parent_field is not None:
        params.append(parent_field)
        query += f" AND parent_field = ${len(params)}"
    await engine.tx.connection.execute(query, *params)


async def _save_child_diff(
    engine: EngineHandle,
    *,
    entity_key: str,
    field_name: str,
    child_bundle: CompiledRequest,
    parent_id: UUID,
    incoming: list[tuple[UUID | None, dict[str, Any]]],
) -> None:
    """Apply a diff-based child save in the parent's transaction (§11).

    Rows carrying a stored id are updated in place, rows without an id are
    inserted, and stored rows missing from the incoming list are deleted.
    The incoming order sets ``idx``, so a reorder is just a PATCH that
    resends the rows in the new order. Unknown ids are 400 (they cannot
    belong to another parent's field, so this is never a hijack).
    """
    spec = child_bundle.spec
    current = await _load_child_rows(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        bundle=child_bundle,
        parent_id=parent_id,
        parent_field=field_name,
    )
    known_ids = {row["id"] for row in current}
    field_names = set(spec.writable) | set(spec.read_only)
    unique_columns = await _unique_index_columns(
        engine.tx.connection, child_bundle.schema, child_bundle.table
    )
    try:
        seen: set[UUID] = set()
        for index, (row_id, values) in enumerate(incoming):
            columns, custom = spec.split_storage(values)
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
            if row_id not in known_ids:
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
            assignments: list[str] = []
            params: list[Any] = []
            for name in spec.column_fields:
                if name in columns:
                    params.append(_bind_value(columns[name]))
                    assignments.append(f'"{_check_identifier("column", name)}" = ${len(params)}')
            params.append(json.dumps(custom, default=_json_default))
            assignments.append(f'"custom" = ${len(params)}')
            params.append(index)
            assignments.append(f'"idx" = ${len(params)}')
            params.append(engine.user_id)
            assignments.append(f'"modified_by" = ${len(params)}')
            assignments.append('"modified_at" = now()')
            assignments.append('"version" = "version" + 1')
            params.extend([row_id, engine.tenant_id])
            id_pos, tenant_pos = len(params) - 1, len(params)
            await engine.tx.connection.execute(
                f"UPDATE {_qualified(child_bundle)} SET {', '.join(assignments)}"
                f" WHERE id = ${id_pos} AND tenant_id = ${tenant_pos} AND deleted_at IS NULL",
                *params,
            )
        for stored_id in known_ids:
            if stored_id not in seen:
                await engine.tx.connection.execute(
                    f"DELETE FROM {_qualified(child_bundle)}"
                    " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
                    stored_id,
                    engine.tenant_id,
                )
    except asyncpg.PostgresError as exc:
        reraise_db_error(
            child_bundle.entity.key, exc, unique_columns=unique_columns, field_names=field_names
        )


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
    await engine.tx.connection.execute(
        f"INSERT INTO {_qualified(child_bundle)}"
        f" (tenant_id, parent_id, parent_field, idx, owner_id, created_by, modified_by{extra},"
        ' "custom")'
        f" SELECT tenant_id, $1, parent_field, idx, owner_id, created_by, modified_by{extra},"
        ' "custom"'
        f" FROM {_qualified(child_bundle)}"
        " WHERE tenant_id = $2 AND parent_id = $3 AND parent_field = $4"
        " AND deleted_at IS NULL",
        target_parent_id,
        engine.tenant_id,
        source_parent_id,
        parent_field,
    )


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
    columns, custom = spec.split_storage(validated)

    naming_rule = compiled.naming.get("series") if isinstance(compiled.naming, dict) else None
    if not isinstance(naming_rule, str) or not naming_rule:
        raise errors.IntegrationError(f"Entity {entity_key!r} has no naming series in v0")
    columns["name"] = await naming.allocate_name(
        engine.tx.connection, tenant_id=engine.tenant_id, series=naming_rule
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
        _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right=right)
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(entity=compiled, etag=etag, spec=spec, schema=schema, table=table)
    _require_parent_entity(bundle, entity_key, action)
    clause, extra = _record_clause(engine, grants, spec, entity_key, "read", offset=2)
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
    controller = _build_controller(engine.registries, entity_key, doc)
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
    controller = _build_controller(engine.registries, entity_key, doc)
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


# ---------------------------------------------------------------------------
# List (filter DSL + keyset pagination on (sort_field, id))
# ---------------------------------------------------------------------------


def _filter_fields(spec: WriteSpec) -> dict[str, FilterField]:
    fields: dict[str, FilterField] = {
        "id": FilterField(name="id", column="id", fieldtype="uuid"),
        "name": FilterField(name="name", column="name"),
        "docstatus": FilterField(name="docstatus", column="docstatus", fieldtype="int"),
        "workflow_state": FilterField(name="workflow_state", column="workflow_state"),
        "owner_id": FilterField(name="owner_id", column="owner_id", fieldtype="uuid"),
        "created_at": FilterField(name="created_at", column="created_at", fieldtype="datetime"),
        "created_by": FilterField(name="created_by", column="created_by", fieldtype="uuid"),
        "modified_at": FilterField(name="modified_at", column="modified_at", fieldtype="datetime"),
        "modified_by": FilterField(name="modified_by", column="modified_by", fieldtype="uuid"),
        "version": FilterField(name="version", column="version", fieldtype="int"),
    }
    for name, fieldtype in spec.field_types.items():
        mapped = _FILTERABLE_TYPES.get(fieldtype)
        if mapped is None:
            continue
        if name in spec.custom_fields:
            declared = FilterField(name=name, column="custom", custom_key=name, fieldtype=mapped)
            fields[name] = declared
            fields[f"custom.{name}"] = declared
        else:
            fields[name] = FilterField(name=name, column=name, fieldtype=mapped)
    if spec.is_child:
        # Structural link columns keep child rows joinable in reports (§6.2).
        fields["parent_id"] = FilterField(name="parent_id", column="parent_id", fieldtype="uuid")
        fields["parent_field"] = FilterField(name="parent_field", column="parent_field")
        fields["idx"] = FilterField(name="idx", column="idx", fieldtype="int")
    return fields


def _parse_order_by(spec: WriteSpec, order_by: str | None) -> tuple[str, str, FieldType]:
    """Resolve ``order_by`` to ``(column, direction, filter-field type)``.

    Accepts one field with an optional ``-`` prefix for descending; the
    default is ``modified_at`` descending. Only real columns sort in v0
    (custom JSONB keyset ordering arrives later); unknown fields are 400.
    The returned column always passes through :func:`_check_identifier`:
    sort names originate from metadata, but every identifier that reaches
    SQL text goes through that one function.
    """
    raw = (order_by or "").strip()
    if not raw:
        return "modified_at", "desc", "datetime"
    if "," in raw:
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: only one sort field is supported in v0",
            field_errors=[{"field": "order_by", "message": "only one sort field is supported"}],
        )
    direction = "asc"
    name = raw
    if raw.startswith("-"):
        direction = "desc"
        name = raw[1:]
    if name in _SORTABLE_STANDARD:
        return _check_identifier("column", name), direction, _SORTABLE_STANDARD[name]
    if spec.is_child and name in _CHILD_SORTABLE:
        return _check_identifier("column", name), direction, _CHILD_SORTABLE[name]
    if name in spec.custom_fields:
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: custom fields cannot sort in v0",
            field_errors=[{"field": "order_by", "message": "custom fields cannot sort in v0"}],
        )
    mapped = _FILTERABLE_TYPES.get(spec.field_types.get(name, ""))
    if name and name in spec.column_fields and mapped is not None:
        return _check_identifier("column", name), direction, mapped
    raise errors.ValidationError(
        f"Invalid order_by {order_by!r}: unknown or unsortable field {name!r}",
        field_errors=[{"field": "order_by", "message": f"unknown or unsortable field {name!r}"}],
    )


def _cursor_json(value: Any) -> Any:
    if isinstance(value, UUID | datetime | date | time | Decimal):
        return str(value)
    return value


def _cursor_python(fieldtype: FieldType, value: Any) -> Any:
    if fieldtype == "datetime":
        parsed = datetime.fromisoformat(str(value))
        return parsed
    if fieldtype == "date":
        return date.fromisoformat(str(value))
    if fieldtype == "time":
        return time.fromisoformat(str(value))
    if fieldtype == "decimal":
        return Decimal(str(value))
    if fieldtype == "boolean":
        return bool(value)
    if fieldtype == "int":
        return int(str(value))
    if fieldtype == "uuid":
        return UUID(str(value))
    if not isinstance(value, str):
        raise errors.ValidationError(
            "Invalid cursor: sort value has the wrong type",
            field_errors=[{"field": "cursor", "message": "sort value has the wrong type"}],
        )
    return value


def _encode_cursor(column: str, direction: str, value: Any, document_id: UUID) -> str:
    payload = {"f": column, "d": direction, "v": _cursor_json(value), "i": str(document_id)}
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def _decode_cursor(
    raw: str, *, column: str, direction: str, fieldtype: FieldType
) -> tuple[Any, UUID]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
    except (ValueError, binascii.Error) as exc:
        raise errors.ValidationError(
            "Invalid cursor: not decodable",
            field_errors=[{"field": "cursor", "message": "cursor is not decodable"}],
        ) from exc
    if (
        not isinstance(payload, dict)
        or payload.get("f") != column
        or payload.get("d") != direction
        or "v" not in payload
        or "i" not in payload
    ):
        raise errors.ValidationError(
            "Invalid cursor: does not match this list (sort field or direction changed)",
            field_errors=[{"field": "cursor", "message": "cursor does not match this list"}],
        )
    try:
        value = _cursor_python(fieldtype, payload["v"])
        document_id = UUID(str(payload["i"]))
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise errors.ValidationError(
            "Invalid cursor: sort value or id is malformed",
            field_errors=[{"field": "cursor", "message": "cursor value is malformed"}],
        ) from exc
    return value, document_id


def _offset_placeholders(sql: str, offset: int) -> str:
    return re.sub(r"\$(\d+)", lambda match: f"${int(match.group(1)) + offset}", sql)


async def list_documents(
    engine: EngineHandle,
    entity_key: str,
    *,
    filters: str | None,
    fields: str | None,
    order_by: str | None,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    """List documents with filter DSL and keyset pagination (§12)."""
    if not 1 <= limit <= _LIST_LIMIT_MAX:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {_LIST_LIMIT_MAX}",
            field_errors=[{"field": "limit", "message": "must be between 1 and 200"}],
        )
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    spec = bundle.spec
    grants = await _bundle_for(engine, entity_key)
    _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    column, direction, fieldtype = _parse_order_by(spec, order_by)

    readable = {**dict.fromkeys(READABLE_STANDARD_FIELDS), **dict.fromkeys(spec.writable)}
    if spec.is_child:
        readable.update(dict.fromkeys(CHILD_LINK_COLUMNS))
    readable.pop("custom", None)
    readable.pop("deleted_at", None)
    if fields is not None:
        wanted = [name.strip() for name in fields.split(",") if name.strip()]
        unknown = sorted(name for name in wanted if name not in readable)
        if unknown:
            raise errors.ValidationError(
                f"Invalid fields {unknown[0]!r}: unknown field",
                field_errors=[
                    {"field": name, "message": f"unknown field {name!r}"} for name in unknown
                ],
            )
        selected = ["id", *(name for name in wanted if name != "id")]
    else:
        selected = list(readable)
    # Only physical columns are selected; custom fields ride along in the
    # `custom` JSONB column and are projected after the read.
    column_field_names = set(spec.column_fields)
    select_names = [
        "custom",
        *(
            name
            for name in selected
            if name != "custom"
            and (
                name in READABLE_STANDARD_FIELDS
                or name in column_field_names
                or (spec.is_child and name in CHILD_LINK_COLUMNS)
            )
        ),
    ]
    select_list = ", ".join(f'"{_check_identifier("column", name)}"' for name in select_names)

    params: list[Any] = [engine.tenant_id]
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    if filters is not None:
        node = _parse_json_object(filters, what="filters")
        predicate = compile_filter(node, fields=_filter_fields(spec))
        if predicate is not None:
            sql, bound = compile_to_sql(predicate)
            params.extend(list(bound.values()))
            clauses.append(f"({_offset_placeholders(sql, 1)})")
    record_clause, record_params = _record_clause(
        engine, grants, spec, entity_key, "read", offset=len(params)
    )
    if record_clause is not None:
        params.extend(record_params)
        clauses.append(record_clause)
    if cursor is not None:
        cursor_value, cursor_id = _decode_cursor(
            cursor, column=column, direction=direction, fieldtype=fieldtype
        )
        params.append(cursor_value)
        value_pos = len(params)
        params.append(cursor_id)
        id_pos = len(params)
        quoted = f'"{column}"'
        if cursor_value is None:
            clauses.append(f'({quoted} IS NULL AND "id" > ${id_pos})')
        elif direction == "asc":
            clauses.append(
                f"({quoted} > ${value_pos} OR {quoted} IS NULL"
                f' OR ({quoted} = ${value_pos} AND "id" > ${id_pos}))'
            )
        else:
            clauses.append(
                f"({quoted} < ${value_pos} OR {quoted} IS NULL"
                f' OR ({quoted} = ${value_pos} AND "id" > ${id_pos}))'
            )
    params.append(limit + 1)
    limit_pos = len(params)
    rows = await engine.tx.connection.fetch(
        f"SELECT {select_list} FROM {_qualified(bundle)}"
        f" WHERE {' AND '.join(clauses)}"
        f' ORDER BY "{column}" {"DESC" if direction == "desc" else "ASC"} NULLS LAST, "id" ASC'
        f" LIMIT ${limit_pos}",
        *params,
    )
    overflow = len(rows) > limit
    page = rows[:limit]
    readable_names = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=spec, compiled=bundle.entity
    )
    if spec.is_child:
        readable_names |= set(CHILD_LINK_COLUMNS)
    items = [_strip_unreadable(_row_to_document(row), readable=readable_names) for row in page]
    if fields is not None:
        keep = set(selected)
        items = [{k: v for k, v in item.items() if k in keep} for item in items]
    next_cursor = (
        _encode_cursor(column, direction, page[-1][column], page[-1]["id"])
        if overflow and page
        else None
    )
    return {"items": items, "next_cursor": next_cursor}


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


@router.get(
    "/{entity}",
    responses={
        400: {"description": "Bad filter, fields, order_by, limit or cursor"},
        404: {"description": "Unknown entity"},
    },
)
async def list_resources(
    entity: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    filters: str | None = None,
    fields: str | None = None,
    order_by: str | None = None,
    limit: int = _LIST_LIMIT_DEFAULT,
    cursor: str | None = None,
) -> JSONResponse:
    """List documents with filter DSL and keyset pagination (§12)."""
    result = await list_documents(
        _engine(ctx, tx, registries),
        entity,
        filters=filters,
        fields=fields,
        order_by=order_by,
        limit=limit,
        cursor=cursor,
    )
    return JSONResponse(content=result)


@router.post(
    "/{entity}",
    status_code=201,
    responses={
        400: {"description": "Validation failed"},
        404: {"description": "Unknown entity"},
    },
)
async def create_resource(
    entity: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Create a document through the §11 lifecycle (201 with the document)."""
    body = await _json_body(request)
    document = await create_document(_engine(ctx, tx, registries), entity, body)
    return JSONResponse(status_code=201, content=document)


@router.get(
    "/{entity}/{document_id}",
    responses={
        404: {"description": "Unknown entity or document"},
    },
)
async def get_resource(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Read one document by id (404 when missing, deleted or foreign)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    document = await read_document(_engine(ctx, tx, registries), entity, wanted)
    return JSONResponse(content=document)


@router.post(
    "/{entity}/{document_id}/actions/{action}",
    responses={
        400: {"description": "Wrong state, non-submittable entity or bad version"},
        404: {"description": "Unknown entity, document or action"},
        409: {"description": "Stale version or name clash on amend"},
    },
)
async def run_lifecycle_action(
    entity: str,
    document_id: str,
    action: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Run a lifecycle action: ``submit``, ``cancel`` or ``amend`` (§11, §12)."""
    if action not in _ACTION_RIGHTS:
        raise errors.NotFound(f"Unknown {entity} action {action!r}")
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    body = await _json_body(request)
    engine = _engine(ctx, tx, registries)
    if action == "submit":
        document = await submit_document(engine, entity, wanted, body)
    elif action == "cancel":
        document = await cancel_document(engine, entity, wanted, body)
    else:
        document = await amend_document(engine, entity, wanted, body)
    return JSONResponse(content=document)


@router.delete(
    "/{entity}/{document_id}",
    responses={
        400: {"description": "Missing version or submitted document"},
        404: {"description": "Unknown entity or document"},
        409: {"description": "Stale version"},
    },
)
async def delete_resource(
    entity: str,
    document_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Delete a draft outright (204) or soft-delete a cancelled document (§11)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    body = await _json_body(request)
    result = await delete_document(_engine(ctx, tx, registries), entity, wanted, body)
    if result is None:
        return Response(status_code=204)
    return JSONResponse(content=result)


@router.patch(
    "/{entity}/{document_id}",
    responses={
        400: {"description": "Validation failed or version missing"},
        404: {"description": "Unknown entity or document"},
        409: {"description": "Stale version or non-editable document"},
    },
)
async def patch_resource(
    entity: str,
    document_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Patch a document; the body must carry the current ``version`` (§11)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    body = await _json_body(request)
    document = await patch_document(_engine(ctx, tx, registries), entity, wanted, body)
    return JSONResponse(content=document)
