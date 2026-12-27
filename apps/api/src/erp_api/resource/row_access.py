"""Access to the rows of child tables follows the parent document (issue #415).

A child row has no customer, owner or share of its own: whether a user may
see it is decided by the document it belongs to. This module turns that
into the two answers every read path already asks for, so no endpoint
needs its own check:

- :func:`rows_reachable` for the grant gate (``compiled._ensure_any_grant``);
- :func:`row_clause` for the row filter (``compiled._record_clause``).

A row is visible when its parent is live, the parent's own filter for the
same right lets it through (record rules, owner rule, User Permissions and
shares), and the caller may see the ``table`` field the row sits in. A child
type used by several parents follows the one its row belongs to; a child of
a child is judged through every level. A parent the caller cannot read, or a
row no known parent field claims, is hidden.

Rules written for the child type itself still narrow its lists: record rules
on it, and User Permissions on its link fields. They never open a row, and a
share of the parent overrides them as it does on the parent. The owner of a
row does not count: that is only whoever added the line.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.permissions import (
    PermissionBundle,
    readable_fields,
    record_filter,
    share_grants,
    writable_fields,
)

from erp_api.models import WriteSpec
from erp_api.resource.common import _offset_placeholders
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _compile_rule_node,
    _qualified,
    _read_spec,
    _record_clause,
    _role_rules,
    _user_permission_clause,
    action_allowed,
)


@dataclass(frozen=True, slots=True)
class _ParentAccess:
    """One parent type of a child type, and how the caller reaches its rows."""

    parent: CompiledRequest
    grants: PermissionBundle
    #: Every ``table`` field of the parent that holds the child type.
    fields: tuple[str, ...]
    #: Those the caller's roles open, on the documents the parent filter allows.
    role_fields: tuple[str, ...]
    #: Those only a share opens, on the shared documents alone.
    share_fields: tuple[str, ...]
    shared_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class _Reached:
    """A parent the caller reaches, with the filter its documents pass (``None``: all)."""

    access: _ParentAccess
    clause: str | None
    values: list[Any]


class _Binds:
    """Bound values of one fragment, numbered after the ``offset`` the caller bound."""

    def __init__(self, offset: int) -> None:
        self.offset = offset
        self.values: list[Any] = []

    def add(self, value: Any) -> str:
        """Bind one value and return its placeholder."""
        self.values.append(value)
        return f"${self.offset + len(self.values)}"

    def splice(self, clause: str, values: list[Any]) -> str:
        """Take over a fragment numbered from ``$1``, behind the values so far."""
        shifted = _offset_placeholders(clause, self.offset + len(self.values))
        self.values.extend(values)
        return shifted


async def _parent_access(
    engine: EngineHandle,
    bundle: PermissionBundle,
    right: str,
    *,
    roles: Sequence[str],
    user_id: UUID,
) -> tuple[_ParentAccess, ...]:
    """The parents of ``bundle``'s child type, with what ``right`` opens on each.

    Asked by the gate and again by the filter, so kept for the request.
    """
    key = ("row_access", engine.tenant_id, user_id, tuple(roles), bundle.entity_key, right)
    if key not in engine.permissions.derived:
        engine.permissions.derived[key] = await _load_parent_access(
            engine, bundle, right, roles=roles, user_id=user_id
        )
    found: tuple[_ParentAccess, ...] = engine.permissions.derived[key]
    return found


async def _load_parent_access(
    engine: EngineHandle,
    bundle: PermissionBundle,
    right: str,
    *,
    roles: Sequence[str],
    user_id: UUID,
) -> tuple[_ParentAccess, ...]:
    connection, tenant_id = engine.tx.connection, engine.tenant_id
    blocked = await engine.permissions.for_blocked_modules(
        connection, tenant_id=tenant_id, user_id=user_id
    )
    # Like for a document, only a grant on the type itself opens it by role.
    granted = any(right in row.rights for row in bundle.for_roles(roles))
    found: list[_ParentAccess] = []
    for parent_key in bundle.parents:
        try:
            parent, _ = await _read_spec(engine.tx, tenant_id, parent_key)
        except errors.NotFound:
            continue  # An inactive parent type: nobody can read its documents.
        levels = [
            (item.name, item.permlevel)
            for item in parent.entity.fields
            if item.type == "table" and item.target == bundle.entity_key
        ]
        if not levels:
            continue
        grants = await _bundle_for(engine, parent_key)
        role_fields: list[str] = []
        # A share to edit leaves read-only tables closed: its giver need not hold ``write`` there.
        shareable = (
            parent.spec.writable_child_targets if right == "write" else parent.spec.child_targets
        )
        shared: tuple[UUID, ...] = ()
        if parent.entity.module not in blocked:
            if granted and any(right in row.rights for row in grants.for_roles(roles)):
                visible = writable_fields if right == "write" else readable_fields
                role_fields = visible(grants, roles=roles, entity_key=parent_key, fields=levels)
            if not grants.is_child:  # Only documents are shared, never rows.
                shares = await engine.permissions.for_document_shares(
                    connection, tenant_id=tenant_id, user_id=user_id, entity_key=parent_key
                )
                shared = tuple(UUID(row.document_id) for row in shares if share_grants(row, right))
        found.append(
            _ParentAccess(
                parent=parent,
                grants=grants,
                fields=tuple(name for name, _ in levels),
                role_fields=tuple(role_fields),
                share_fields=tuple(
                    name
                    for name, level in levels
                    if shared and level == 0 and name in shareable and name not in role_fields
                ),
                shared_ids=shared,
            )
        )
    return tuple(found)


async def row_action_allowed(
    engine: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    row_id: UUID,
    right: str,
) -> bool:
    """:func:`compiled.action_allowed` for a row: may the caller do this to its document?"""
    connection, tenant_id = engine.tx.connection, engine.tenant_id
    row = await connection.fetchrow(
        f"SELECT parent_id, parent_field FROM {_qualified(request)}"  # noqa: S608 identifiers from metadata, values bound
        " WHERE id = $1 AND tenant_id = $2",
        row_id,
        tenant_id,
    )
    if row is None:
        return False
    for access in await _parent_access(
        engine, bundle, right, roles=engine.roles, user_id=engine.user_id
    ):
        if row["parent_field"] not in (*access.role_fields, *access.share_fields):
            continue
        # Several parent types may use the same field name: only one holds the id.
        held = await connection.fetchval(
            f"SELECT 1 FROM {_qualified(access.parent)} WHERE id = $1 AND tenant_id = $2",  # noqa: S608 identifiers from metadata, values bound
            row["parent_id"],
            tenant_id,
        )
        if held is not None:
            return await action_allowed(
                engine, access.grants, access.parent, row["parent_id"], right
            )
    return False


async def shared_parent_ids(engine: EngineHandle, bundle: PermissionBundle) -> set[str]:
    """Documents shared with the caller whose rows of this child type are open to them."""
    parents = await _parent_access(
        engine, bundle, "read", roles=engine.roles, user_id=engine.user_id
    )
    return {str(document_id) for access in parents for document_id in access.shared_ids}


async def rows_reachable(engine: EngineHandle, bundle: PermissionBundle, right: str) -> bool:
    """Whether the caller holds ``right`` on rows of this child type at all.

    Either through a role that grants it on the child type and on a parent
    type, or through a share of a parent document. Which rows follow is
    :func:`row_clause`'s answer.
    """
    parents = await _parent_access(
        engine, bundle, right, roles=engine.roles, user_id=engine.user_id
    )
    return any(access.role_fields or access.share_fields for access in parents)


async def row_clause(
    engine: EngineHandle,
    bundle: PermissionBundle,
    spec: WriteSpec,
    right: str,
    *,
    offset: int,
    table_alias: str | None = None,
    roles: Sequence[str] | None = None,
    user_id: UUID | str | None = None,
    _path: tuple[str, ...] = (),
) -> tuple[str, list[Any]]:
    """The filter for rows of a child type, in ``_record_clause``'s shape.

    One uncorrelated ``IN`` over the visible parents, so the planner is free
    to probe the parent's primary key per row or to start from a few parents
    and use the child's ``(parent_id, parent_field, idx)`` index. A caller who
    may see every document of every parent only skips the rows of deleted ones
    (:func:`_rows_of_live_parents`), which costs far less over a whole table.
    """
    entity_key = bundle.entity_key
    acting_roles = engine.roles if roles is None else roles
    acting_user = engine.user_id if user_id is None else UUID(str(user_id))
    path = (*_path, entity_key)
    parents = await _parent_access(engine, bundle, right, roles=acting_roles, user_id=acting_user)
    alias = f"__parent{len(_path)}"
    # A type nested in itself has no fixed depth to follow: its deeper rows
    # stay hidden, like those of a parent nothing opens.
    reached = [
        _Reached(
            access,
            *await _parent_filter(
                engine,
                access,
                right,
                alias=alias,
                roles=acting_roles,
                user_id=acting_user,
                path=path,
            ),
        )
        for access in parents
        if access.grants.entity_key not in path and (access.role_fields or access.share_fields)
    ]
    if not reached:
        return "FALSE", []
    binds = _Binds(offset)
    column = f'"{table_alias}".' if table_alias is not None else ""
    everything = len(reached) == len(bundle.parents) and all(
        item.clause is None and item.access.role_fields == item.access.fields for item in reached
    )
    build = _rows_of_live_parents if everything else _rows_of_visible_parents
    sql = build(reached, binds=binds, tenant_id=engine.tenant_id, alias=alias, column=column)
    own, extra = await _own_rules(
        engine,
        bundle,
        spec,
        right,
        offset=offset + len(binds.values),
        table_alias=table_alias,
        roles=acting_roles,
        user_id=acting_user,
    )
    if own is not None:
        binds.values.extend(extra)
        shared_ids = [document_id for access in parents for document_id in access.shared_ids]
        if shared_ids:
            own = f'({own} OR {column}"parent_id" = ANY({binds.add(shared_ids)}::uuid[]))'
        sql += f" AND {own}"
    return f"({sql})", binds.values


def _rows_of_visible_parents(
    reached: Sequence[_Reached], *, binds: _Binds, tenant_id: UUID, alias: str, column: str
) -> str:
    """Rows whose parent passes its own filter, each in a table field the caller may see."""
    selects: list[str] = []
    for item in reached:
        access = item.access
        source = (
            f'FROM {_qualified(access.parent)} AS "{alias}"'
            f' WHERE "{alias}"."tenant_id" = {binds.add(tenant_id)}'
            f' AND "{alias}"."deleted_at" IS NULL'
        )
        if access.role_fields:
            allowed = ""
            if item.clause is not None:
                allowed = f" AND {binds.splice(item.clause, item.values)}"
            selects += [
                f'SELECT "{alias}"."id", {binds.add(name)}::text {source}{allowed}'
                for name in access.role_fields
            ]
        if access.share_fields:
            shared = f' AND "{alias}"."id" = ANY({binds.add(list(access.shared_ids))}::uuid[])'
            selects += [
                f'SELECT "{alias}"."id", {binds.add(name)}::text {source}{shared}'
                for name in access.share_fields
            ]
    return f'({column}"parent_id", {column}"parent_field") IN ({" UNION ALL ".join(selects)})'


def _rows_of_live_parents(
    reached: Sequence[_Reached], *, binds: _Binds, tenant_id: UUID, alias: str, column: str
) -> str:
    """Rows in a known table field whose document is not deleted.

    The inner select shows only ``gone``, so an unqualified ``parent_id`` is
    the row's own whatever the caller named its table.
    """
    names = sorted({name for item in reached for name in item.access.fields})
    conditions = [f'{column}"parent_field" = ANY({binds.add(names)}::text[])']
    conditions += [
        f'NOT EXISTS (SELECT 1 FROM (SELECT "id" AS "gone" FROM {_qualified(item.access.parent)}'  # noqa: S608 identifiers from metadata, values bound
        f' WHERE "tenant_id" = {binds.add(tenant_id)} AND "deleted_at" IS NOT NULL) AS "{alias}"'
        f' WHERE "{alias}"."gone" = {column}"parent_id")'
        for item in reached
    ]
    return " AND ".join(conditions)


async def _parent_filter(
    engine: EngineHandle,
    access: _ParentAccess,
    right: str,
    *,
    alias: str,
    roles: Sequence[str],
    user_id: UUID,
    path: tuple[str, ...],
) -> tuple[str | None, list[Any]]:
    """The parent's own filter; a parent that is a child row itself goes one level up."""
    if access.grants.is_child:
        return await row_clause(
            engine,
            access.grants,
            access.parent.spec,
            right,
            offset=0,
            table_alias=alias,
            roles=roles,
            user_id=user_id,
            _path=path,
        )
    return await _record_clause(
        engine,
        access.grants,
        access.parent.spec,
        access.grants.entity_key,
        right,
        offset=0,
        table_alias=alias,
        roles=roles,
        user_id=user_id,
    )


async def _own_rules(
    engine: EngineHandle,
    bundle: PermissionBundle,
    spec: WriteSpec,
    right: str,
    *,
    offset: int,
    table_alias: str | None,
    roles: Sequence[str],
    user_id: UUID,
) -> tuple[str | None, list[Any]]:
    """Record rules and User Permissions set on the child type itself, compiled."""
    node = await _own_rule_node(engine, bundle, right, roles=roles, user_id=user_id)
    if node is None:
        return None, []
    return _compile_rule_node(
        node, spec, tenant_id=engine.tenant_id, offset=offset, table_alias=table_alias
    )


async def _own_rule_node(
    engine: EngineHandle,
    bundle: PermissionBundle,
    right: str,
    *,
    roles: Sequence[str],
    user_id: UUID,
) -> dict[str, Any] | None:
    nodes = [
        # Without the grants no owner rule is added: a row's owner is no rule.
        record_filter(
            replace(bundle, permissions=()),
            roles=roles,
            user_id=str(user_id),
            tenant_id=str(engine.tenant_id),
            entity_key=bundle.entity_key,
            right=right,
        ),
        await _user_permission_clause(
            engine, entity_key=bundle.entity_key, right=right, user_id=user_id
        ),
    ]
    rules = [node for node in nodes if node is not None]
    return {"and": rules} if rules else None


async def access_rule(
    engine: EngineHandle, entity_key: str, _path: tuple[str, ...] = ()
) -> dict[str, Any]:
    """What decides which documents of ``entity_key`` the caller reads, as data.

    The same facts :func:`compiled._record_clause` and :func:`row_clause` turn
    into SQL, for comparing two moments (:func:`erp_core.sdk.files.still_sees`):
    ``granted`` by a role within ``rule``, plus the ``shared`` ids. Rows of a
    child type have their ``own`` rule and, by parent type, the table fields
    open to them and the rule of the ``documents``.
    """
    bundle = await _bundle_for(engine, entity_key)
    if not bundle.is_child:
        granted = any("read" in row.rights for row in bundle.for_roles(engine.roles))
        shares = await engine.permissions.for_document_shares(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            user_id=engine.user_id,
            entity_key=entity_key,
        )
        return {
            "granted": granted,
            "rule": await _role_rules(engine, bundle, entity_key, "read", roles=engine.roles)
            if granted
            else None,
            "shared": sorted({row.document_id for row in shares if share_grants(row, "read")}),
        }
    path = (*_path, entity_key)
    parents = await _parent_access(
        engine, bundle, "read", roles=engine.roles, user_id=engine.user_id
    )
    return {
        "own": await _own_rule_node(
            engine, bundle, "read", roles=engine.roles, user_id=engine.user_id
        ),
        "parents": {
            access.grants.entity_key: {
                "fields": sorted(access.role_fields),
                "shared_fields": sorted(access.share_fields),
                "shared": sorted(str(item) for item in access.shared_ids),
                "documents": await access_rule(engine, access.grants.entity_key, path),
            }
            for access in parents
            if access.grants.entity_key not in path and (access.role_fields or access.share_fields)
        },
    }


async def sees_every_row(engine: EngineHandle, entity_key: str) -> bool:
    """Whether no access rule can hide a document of ``entity_key`` from the caller.

    For queries that cannot carry the row filter (aggregate query reports).
    ``False`` when the caller reads only through shares or owner grants, or
    any record rule or User Permission applies; for a child type also when a
    parent type, or a ``table`` field holding its rows, is not fully open.
    """
    bundle = await _bundle_for(engine, entity_key)
    rule = record_filter(
        replace(bundle, permissions=()) if bundle.is_child else bundle,
        roles=engine.roles,
        user_id=str(engine.user_id),
        tenant_id=str(engine.tenant_id),
        entity_key=entity_key,
        right="read",
    )
    if rule is not None or not any("read" in row.rights for row in bundle.for_roles(engine.roles)):
        return False
    if await _user_permission_clause(engine, entity_key=entity_key, right="read") is not None:
        return False
    if not bundle.is_child:
        return True
    parents = await _parent_access(
        engine, bundle, "read", roles=engine.roles, user_id=engine.user_id
    )
    for access in parents:
        parent_key = access.grants.entity_key
        if access.role_fields != access.fields or parent_key == entity_key:
            return False
        if not await sees_every_row(engine, parent_key):
            return False
    return True
