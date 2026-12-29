"""Per-request compiled metadata, permissions and hook glue."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.controllers import Controller
from erp_core.data import Table, insert, insert_many
from erp_core.db import EngineTransaction
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.filters import compile_filter, compile_to_sql
from erp_core.kernel.erasures import record_name
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.outbox import publish_outbox
from erp_core.permissions import (
    PermissionBundle,
    PermissionStore,
    UserPermissionRow,
    can,
    forbidden,
    forbidden_document,
    permitted_values,
    readable_fields,
    record_filter,
    require_module_allowed,
    share_allows,
    share_grants,
    user_permission_defaults,
    user_permission_filter,
    writable_fields,
)
from erp_core.registries import EngineRegistries
from erp_core.store import entity_write_table
from erp_core.tables import CHANGE_LOG, OUTBOX

from erp_api.models import READABLE_STANDARD_FIELDS, WriteSpec, get_write_spec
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
    from erp_core.modules.features import FeaturesView
    from erp_core.services import ServiceRegistry

    from erp_api.resource.write import RequestHookContext


# ---------------------------------------------------------------------------
# Compiled metadata + write spec per request
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompiledRequest:
    """A resource request resolved against the compiled entity metadata.

    ``alias`` is the name a statement gives the table (``FROM … AS "alias"``).
    Filters and sorts take it from here, and nowhere else.
    """

    entity: CompiledEntity
    etag: str
    spec: WriteSpec
    schema: str
    table: str
    alias: str | None = None

    @property
    def table_name(self) -> str:
        """What a condition calls the table: its alias, or its own name."""
        return self.alias or self.table

    def column(self, name: str) -> str:
        """A column in SQL; it names the table only where a statement renamed it."""
        quoted = f'"{_check_identifier("column", name)}"'
        return quoted if self.alias is None else f'"{self.alias}".{quoted}'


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


def _qualified(compiled: CompiledRequest, alias: str | None = None) -> str:
    """What a statement reads the entity's records ``FROM``, called ``alias`` if given."""
    return compiled.entity.from_sql(alias)


def entity_table(compiled: CompiledRequest) -> Table:
    """The write-layer :class:`Table` of a compiled entity (§6.2, issue #356)."""
    return entity_write_table(compiled.entity)


def reject_ledger_write(entity_key: str, compiled: CompiledEntity, *, action: str) -> None:
    """Refuse a generic write on an append-only ledger entity (issue #46).

    Ledger tables take entries only through ``erp_core.ledger.post_entries``
    (and corrections through ``reverse_entries``); the generic create /
    update / delete / lifecycle routes would bypass dimension validation,
    the negative-balance check and the balance cache, so they fail here
    with a 400 that names the right path instead of reaching the trigger.
    Reads stay open: auditors list and inspect ledger rows normally.
    """
    if compiled.ledger is not None:
        raise errors.ValidationError(
            f"{entity_key} is an append-only ledger: {action} through the generic"
            " API is refused; post entries through the source document and cancel"
            " to append reversals",
            field_errors=[{"field": "ledger", "message": "entity is append-only"}],
        )


# ---------------------------------------------------------------------------
# Permissions (issue #26, ``ARCHITECTURE.md`` §15)
# ---------------------------------------------------------------------------
async def _bundle_for(engine: EngineHandle, entity_key: str) -> PermissionBundle:
    """Load the effective grant bundle through the request cache."""
    return await engine.permissions.for_entity(
        engine.tx.connection, tenant_id=engine.tenant_id, entity_key=entity_key
    )


async def _ensure_any_grant(
    bundle: PermissionBundle,
    *,
    engine: EngineHandle,
    entity_key: str,
    right: str,
    document_id: UUID | str | None = None,
) -> None:
    """Raise 403 unless a role or scope of the caller grants ``right`` (owner-blind).

    A module profile blocking the entity's module denies first (issue #92),
    whatever the roles allow. A document share grants ``read``/``write`` /
    ``submit``/``share`` on its document without any role (``document_id``
    scopes the check; without it any share of the entity opens the gate
    and the query layer narrows rows to the shared documents). Row
    visibility (record rules, ``if_owner``) is enforced by the query
    layer, which reads hidden rows as 404: this gate only checks that the
    caller holds the right at all. For a child type the right must reach
    its rows through a parent type (:mod:`erp_api.resource.row_access`).
    """
    await require_module_allowed(
        engine.tx,
        engine.permissions,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
    )
    if bundle.is_child:
        from erp_api.resource.row_access import rows_reachable

        if await rows_reachable(engine, bundle, right):
            return
        raise forbidden(entity_key, right)
    if any(right in row.rights for row in bundle.for_roles(engine.roles)):
        return
    if await share_allows(
        engine.permissions,
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
        right=right,
        document_id=document_id,
    ):
        return
    raise forbidden(entity_key, right)


async def _record_clause(
    engine: EngineHandle,
    bundle: PermissionBundle,
    spec: WriteSpec,
    entity_key: str,
    right: str,
    *,
    offset: int,
    table_alias: str | None = None,
    roles: Sequence[str] | None = None,
    user_id: UUID | str | None = None,
) -> tuple[str | None, list[Any]]:
    """Compile the record filter to SQL (``(clause, params)`` or ``None``).

    ``offset`` is added to the filter's 1-based ``$n`` placeholders, matching
    the ``_offset_placeholders`` convention used for user filters.
    ``table_alias`` renders the clause against a joined table (issue #25).
    User Permission restrictions (issue #92) are ANDed in; compiled metadata
    is process-cached so the extra lookup costs no query.

    Record rules and User Permissions only narrow what a role grants: a
    caller without a role grant for ``right`` reaches the documents shared
    with them and nothing else. The whole table of combinations is in the
    contributor docs (``internal/api/access.md``).

    Rows of a child type follow their parent document instead
    (:mod:`erp_api.resource.row_access`, issue #415).
    """
    if spec.is_child:
        from erp_api.resource.row_access import row_clause

        return await row_clause(
            engine,
            bundle,
            spec,
            right,
            offset=offset,
            table_alias=table_alias,
            roles=roles,
            user_id=user_id,
        )
    reached = await _reached_documents(
        engine, bundle, entity_key, right, roles=roles, user_id=user_id
    )
    if not reached:
        return "FALSE", []
    first = reached[0]
    if first is None:
        return None, []
    # A share opens its document outside the roles (and their record rules).
    node = first if len(reached) == 1 else {"or": reached}
    return _compile_rule_node(
        node, spec, tenant_id=engine.tenant_id, offset=offset, table_alias=table_alias
    )


async def _reached_documents(
    engine: EngineHandle,
    bundle: PermissionBundle,
    entity_key: str,
    right: str,
    *,
    roles: Sequence[str] | None = None,
    user_id: UUID | str | None = None,
) -> list[dict[str, Any] | None]:
    """The filters of the documents a caller reaches: one for the role, one for the shares.

    A document that passes any of them is reached. Where nothing narrows the
    role the filter is ``None`` and the only one: a share adds nothing to it.
    """
    acting_roles = engine.roles if roles is None else roles
    reached: list[dict[str, Any] | None] = []
    if any(right in row.rights for row in bundle.for_roles(acting_roles)):
        rule = await _role_rules(
            engine, bundle, entity_key, right, roles=acting_roles, user_id=user_id
        )
        if rule is None:
            return [None]
        reached.append(rule)
    share_node = await _document_share_clause(
        engine, entity_key=entity_key, right=right, user_id=user_id
    )
    if share_node is not None:
        reached.append(share_node)
    return reached


async def _role_rules(
    engine: EngineHandle,
    bundle: PermissionBundle,
    entity_key: str,
    right: str,
    *,
    roles: Sequence[str],
    user_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """What narrows a role grant: owner-only, record rules, User Permissions (or None)."""
    node = record_filter(
        bundle,
        roles=roles,
        user_id=str(engine.user_id) if user_id is None else str(user_id),
        tenant_id=str(engine.tenant_id),
        entity_key=entity_key,
        right=right,
    )
    user_node = await _user_permission_clause(
        engine, entity_key=entity_key, right=right, user_id=user_id
    )
    if node is None or user_node is None:
        return user_node if node is None else node
    return {"and": [node, user_node]}


async def document_matches(
    engine: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    document_id: UUID,
    right: str,
) -> bool:
    """Whether a live document or row passes the filter every query gets for ``right``."""
    clause, values = await _record_clause(
        engine, bundle, request.spec, bundle.entity_key, right, offset=2
    )
    found = await engine.tx.connection.fetchval(
        f"SELECT 1 FROM {_qualified(request)}"  # noqa: S608 identifiers from metadata, values bound
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
        + (f" AND {clause}" if clause is not None else ""),
        document_id,
        engine.tenant_id,
        *values,
    )
    return found is not None


#: Rights that show a readable document in another form and change nothing.
_VIEWING_RIGHTS: Final = frozenset({"print", "export", "email"})


async def action_allowed(
    engine: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    document_id: UUID,
    right: str,
) -> bool:
    """Whether the caller may use ``right`` on a document they can already read.

    A role's right reaches the documents the role itself lets the caller
    read; a document they see only because it was shared needs the right on
    the share, so a read share never turns into a change. ``write`` also
    keeps to the record rules set for it. Owner-only grants are not judged
    here: the generic writes take them owner-blind (``internal/api/access.md``).
    Printing and exporting only show what is read already, so the grant is
    enough. For a row the question goes to its document.
    """
    if bundle.is_child:
        from erp_api.resource.row_access import row_action_allowed

        return await row_action_allowed(engine, bundle, request, document_id, right)
    entity_key = bundle.entity_key
    if await share_allows(
        engine.permissions,
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
        right=right,
        document_id=document_id,
    ):
        return True
    granted = {name for row in bundle.for_roles(engine.roles) for name in row.rights}
    if right in _VIEWING_RIGHTS:
        return right in granted
    if not {"read", right} <= granted:
        return False
    rules = [await _role_rules(engine, bundle, entity_key, "read", roles=engine.roles)]
    if right == "write":
        owner_blind = replace(bundle, permissions=())
        rules.append(
            await _role_rules(engine, owner_blind, entity_key, "write", roles=engine.roles)
        )
    nodes = [node for node in rules if node is not None]
    if not nodes:
        return True
    clause, values = _compile_rule_node(
        {"and": nodes}, request.spec, tenant_id=engine.tenant_id, offset=2, table_alias=None
    )
    found = await engine.tx.connection.fetchval(
        f"SELECT 1 FROM {_qualified(request)}"  # noqa: S608 identifiers from metadata, values bound
        f" WHERE id = $1 AND tenant_id = $2 AND {clause}",
        document_id,
        engine.tenant_id,
        *values,
    )
    return found is not None


async def _ensure_action_allowed(
    engine: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    document_id: UUID,
    right: str,
) -> None:
    """403 when the caller only sees the document but may not use ``right`` on it."""
    if not await action_allowed(engine, bundle, request, document_id, right):
        raise forbidden_document(bundle.entity_key, right)


async def right_held(
    engine: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    document: Mapping[str, Any],
    right: str,
) -> bool:
    """:func:`action_allowed` with owner-only grants judged by the stored document.

    For flow actions and for passing a right on: both ask whether the
    caller really holds ``right`` on this very document.
    """
    document_id = UUID(str(document["id"]))
    if await share_allows(
        engine.permissions,
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=bundle.entity_key,
        right=right,
        document_id=document_id,
    ):
        return True
    return can(
        bundle,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=bundle.entity_key,
        right=right,
        doc=document,
    ) and await action_allowed(engine, bundle, request, document_id, right)


def _compile_rule_node(
    node: Mapping[str, Any],
    spec: WriteSpec,
    *,
    tenant_id: UUID,
    offset: int,
    table_alias: str | None,
) -> tuple[str | None, list[Any]]:
    """Compile an access-rule filter to SQL with placeholders after ``offset``."""
    predicate = compile_filter(
        node,
        fields=_filter_fields(spec, table_alias=table_alias),
        tenant_id=tenant_id,
        limited=False,
    )
    if predicate is None:
        return None, []
    sql, bound = compile_to_sql(predicate)
    return f"({_offset_placeholders(sql, offset)})", list(bound.values())


async def _user_permission_clause(
    engine: EngineHandle, *, entity_key: str, right: str, user_id: UUID | str | None = None
) -> dict[str, Any] | None:
    """Compile the caller's User Permission restrictions (or None).

    Loads ``core.user_permission`` through the per-request store and
    restricts every static ``link`` field of ``entity_key`` to the allowed
    values, unless the field opts out (``ignore_user_permissions``).
    """
    resolved_user = engine.user_id if user_id is None else UUID(str(user_id))
    rows = await engine.permissions.for_user_permissions(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=resolved_user,
    )
    if not rows:
        return None
    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    link_fields = [
        (item.name, item.target, item.ignore_user_permissions)
        for item in compiled.fields
        if item.type == "link" and item.target
    ]
    return user_permission_filter(rows, entity_key=entity_key, link_fields=link_fields, right=right)


async def _document_share_clause(
    engine: EngineHandle, *, entity_key: str, right: str, user_id: UUID | str | None = None
) -> dict[str, Any] | None:
    """Compile the caller's document shares of one entity (or None).

    A shared document is readable (and writable, when its flags allow)
    outside the recipient's roles, so the clause lists the shared ids
    for the caller to OR with the role path. Only rights a share can
    carry (``read``/``write``/``submit``/``share``) produce a clause.
    """
    if right not in ("read", "write", "submit", "share"):
        return None
    resolved_user = engine.user_id if user_id is None else UUID(str(user_id))
    rows = await engine.permissions.for_document_shares(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=resolved_user,
        entity_key=entity_key,
    )
    shared = sorted({row.document_id for row in rows if share_grants(row, right)})
    if not shared:
        return None
    return {"field": "id", "op": "in", "value": shared}


def user_permission_link_defaults(
    compiled: CompiledEntity,
    values: dict[str, Any],
    *,
    rows: tuple[UserPermissionRow, ...],
) -> dict[str, Any]:
    """Prefill empty static link fields from the caller's defaults (#92).

    Create path only: a link field left empty takes the ``is_default`` value
    (or the single value when only one applies). Opted-out fields keep
    their value. Returns ``values`` for chaining.
    """
    defaults = user_permission_defaults(rows)
    if not defaults:
        return values
    for item in compiled.fields:
        if item.type != "link" or not item.target or item.ignore_user_permissions:
            continue
        if values.get(item.name) is None and item.target in defaults:
            values[item.name] = defaults[item.target]
    return values


def check_user_permission_links(
    entity_key: str,
    compiled: CompiledEntity,
    values: Mapping[str, Any],
    *,
    rows: tuple[UserPermissionRow, ...],
    emptied: frozenset[str] = frozenset(),
) -> None:
    """Reject link values outside the caller's User Permissions (403).

    Write path (creates and updates, parent and child rows): a value naming
    a document the caller is restricted away from is a 403 naming the field,
    never the allowed values. Opted-out fields are skipped. ``emptied`` are
    the links an update takes away: without its link the document is outside
    the caller's records as well.
    """
    for item in compiled.fields:
        if item.type != "link" or not item.target or item.ignore_user_permissions:
            continue
        if item.name not in values or (values[item.name] is None and item.name not in emptied):
            continue
        allowed = permitted_values(rows, target=item.target, entity_key=entity_key)
        if allowed is not None and str(values[item.name]) not in allowed:
            raise errors.PermissionDenied(
                f"link {item.name!r} on {entity_key} is outside your"
                f" permitted {item.target} records"
            )


def _field_levels(compiled: CompiledEntity) -> list[tuple[str, int]]:
    """Entity field names with their metadata permlevels."""
    return [(item.name, item.permlevel) for item in compiled.fields]


def level0_field_names(compiled: CompiledEntity) -> set[str]:
    """Entity field names at permlevel 0 (share-grantable in slice 1)."""
    return {name for name, level in _field_levels(compiled) if level == 0}


async def share_field_union(
    engine: EngineHandle,
    *,
    entity_key: str,
    compiled: CompiledEntity,
    right: str,
    document_id: UUID | str | None = None,
) -> set[str]:
    """Level-0 field names when a share grants ``right`` on the document.

    Shares carry no permlevel granularity in slice 1: a read share shows
    (and a write share edits) the document's level-0 fields. Returns an
    empty set when no share applies, so callers union unconditionally.
    """
    if document_id is None:
        return set()
    if await share_allows(
        engine.permissions,
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
        right=right,
        document_id=document_id,
    ):
        return level0_field_names(compiled)
    return set()


async def writable_names(
    engine: EngineHandle,
    grants: PermissionBundle,
    compiled: CompiledEntity,
    document_id: UUID,
) -> set[str]:
    """Fields the caller may write on one document, by their level.

    A write share on the document opens its level-0 fields (slice 1).
    """
    by_role = writable_fields(
        grants, roles=engine.roles, entity_key=compiled.key, fields=_field_levels(compiled)
    )
    return set(by_role) | await share_field_union(
        engine,
        entity_key=compiled.key,
        compiled=compiled,
        right="write",
        document_id=document_id,
    )


def row_writable_names(
    child: CompiledEntity, grants: PermissionBundle, *, roles: Sequence[str], shared: bool
) -> set[str]:
    """Columns the caller may write in the rows of a document they may write.

    Row columns keep the levels of the child type. ``shared`` says that a share
    lets the caller write the document: its rows' base fields come with it.
    """
    names = set(
        writable_fields(grants, roles=roles, entity_key=child.key, fields=_field_levels(child))
    )
    return names | level0_field_names(child) if shared else names


def row_readable_names(
    child: CompiledEntity, grants: PermissionBundle, *, roles: Sequence[str]
) -> set[str]:
    """Columns the caller may see in the rows of a document they may read.

    The base columns come with the document: a share can open them, too.
    """
    names = readable_fields(grants, roles=roles, entity_key=child.key, fields=_field_levels(child))
    return set(names) | level0_field_names(child)


async def hidden_columns(
    tx: EngineTransaction,
    permissions: PermissionStore,
    *,
    roles: Sequence[str],
    compiled: CompiledEntity,
) -> dict[str, set[str]]:
    """The columns above the caller's level, for each table field that has some."""
    hidden: dict[str, set[str]] = {}
    for item in compiled.fields:
        if item.type != "table" or item.target is None:
            continue
        child, _ = await get_compiled_entity(tx, tenant_id=tx.tenant_id, entity_key=item.target)
        grants = await permissions.for_entity(
            tx.connection, tenant_id=tx.tenant_id, entity_key=item.target
        )
        shown = row_readable_names(child, grants, roles=roles)
        if names := {column.name for column in child.fields} - shown:
            hidden[item.name] = names
    return hidden


async def read_only_names(
    tx: EngineTransaction,
    permissions: PermissionStore,
    *,
    roles: Sequence[str],
    compiled: CompiledEntity,
    readable: Collection[str],
    writable: Collection[str],
    shared: bool = False,
) -> list[str]:
    """Fields the caller reads but may not write; a column of a table as ``lines.rate``.

    A form needs these to agree with the write path. What the metadata itself
    calls read-only is left out.
    """
    names: list[str] = []
    for item in compiled.fields:
        if item.name not in readable or item.read_only or item.type == "computed":
            continue
        if item.name not in writable:
            names.append(item.name)
            continue
        if item.type != "table" or item.target is None:
            continue
        child, _ = await get_compiled_entity(tx, tenant_id=tx.tenant_id, entity_key=item.target)
        grants = await permissions.for_entity(
            tx.connection, tenant_id=tx.tenant_id, entity_key=item.target
        )
        columns = row_writable_names(child, grants, roles=roles, shared=shared)
        if columns:
            shown = row_readable_names(child, grants, roles=roles) - columns
            names += [
                f"{item.name}.{column.name}"
                for column in child.fields
                if column.name in shown and not column.read_only
            ]
        else:
            names.append(item.name)
    return names


def _shared_by(spec: WriteSpec) -> str:
    """The column a share is found by: rows of a child type come with their document."""
    return "parent_id" if spec.is_child else "id"


async def shared_document_ids(engine: EngineHandle, *, entity_key: str) -> set[str]:
    """Ids of every document shared with the caller on one entity.

    For a child type these are parent documents: the rows a share opens
    carry one of them as ``parent_id``.
    """
    bundle = await _bundle_for(engine, entity_key)
    if bundle.is_child:
        from erp_api.resource.row_access import shared_parent_ids

        return await shared_parent_ids(engine, bundle)
    rows = await engine.permissions.for_document_shares(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
    )
    return {str(row.document_id) for row in rows}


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
    registries: EngineRegistries,
    entity_key: str,
    doc: dict[str, Any],
    *,
    features: FeaturesView | None = None,
    services: ServiceRegistry | None = None,
) -> Controller | None:
    controller_cls = registries.controllers.get(entity_key)
    if controller_cls is None:
        return None
    controller: Controller = controller_cls(doc)
    # Controller contexts (§9.12): graceful feature and service access with
    # the same never-raising contract as request and hook contexts. The
    # base class defaults both to ``None`` (unbound); callers pass the
    # request bindings when the engine handle is in scope.
    controller.features = features
    controller.services = services if services is not None else registries.services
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
    await insert(
        tx.connection,
        OUTBOX,
        {
            "event_type": event_type,
            "entity_key": entity_key,
            "document_id": document_id,
            "payload": json.dumps(payload, default=_json_default),
            "records": [record_name(entity_key, document_id)],
        },
        tenant_id=tenant_id,
    )
    await publish_outbox(tx.connection)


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
    version: int,
) -> None:
    """Write the lifecycle outbox row plus staged hook events (§11, §13.1).

    ``version`` is the post-write document version (from the write's
    ``RETURNING``; the pre-delete version for a hard delete, whose row is
    gone). It lands in the payload so the realtime hint names the
    record's real version — required, so a future write site cannot
    silently drop the hint by forgetting it.
    """
    payload: dict[str, Any] = {
        "values": {key: _jsonable(value) for key, value in changed.items()},
        "docstatus": docstatus,
        "actor": str(engine.user_id),
        "version": version,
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
    if hook_ctx.escalations:
        await insert_many(
            engine.tx.connection,
            CHANGE_LOG,
            [
                {
                    "entity": entity_key,
                    "document_id": document_id,
                    "action": "sudo",
                    "diff": json.dumps({"reason": reason}, default=_json_default),
                    "actor": engine.user_id,
                }
                for reason in hook_ctx.escalations
            ],
        )


async def _read_spec(
    tx: TransactionContext, tenant_id: UUID, entity_key: str, *, alias: str | None = None
) -> tuple[CompiledRequest, str]:
    """Compile metadata and return the request bundle plus SELECT column list."""
    if alias is not None:
        _check_identifier("alias", alias)
    _check_entity_key(entity_key)
    compiled, etag = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)
    spec = get_write_spec(str(tenant_id), entity_key, compiled, etag)
    schema, table = _split_table(compiled.table)
    bundle = CompiledRequest(
        entity=compiled, etag=etag, spec=spec, schema=schema, table=table, alias=alias
    )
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
