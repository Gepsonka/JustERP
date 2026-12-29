"""The write operations: validation, tenant injection and the hook protocol.

Each function validates against the :class:`~erp_core.data.Table`, resolves
the tenant, fires the table's before/after hooks
(:mod:`erp_core.data.write_hooks`) around the statement and leaves the
statement itself to the :class:`~erp_core.data.RowStore` behind the
connection (Postgres, or the in-memory double).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any, Literal
from uuid import UUID

from erp_core.data.components import Component, check_component_access, current_component
from erp_core.data.connection import TenantConnection, TenantScopeError
from erp_core.data.tenant_sql import NULLABLE_TENANT_TABLES
from erp_core.data.write_hooks import RowChange, WriteEvent, WriteOp, WriteWhen, write_hooks
from erp_core.data.writes.expressions import (
    Excluded,
    Expr,
    InRows,
    Predicate,
    Where,
    WhereKey,
    WriteError,
    identifier,
)
from erp_core.data.writes.rowstore import RowStore, Upsert, check_index_where, store_for
from erp_core.data.writes.table import Table

__all__ = [
    "delete",
    "delete_where",
    "insert",
    "insert_many",
    "raw_write",
    "update",
    "update_where",
    "upsert",
    "upsert_many",
]

_RETURNING_ALL = re.compile(r"\bRETURNING\s+\*\s*;?\s*$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Validation shared by every store
# ---------------------------------------------------------------------------
def _check_component(connection: Any, table: Table) -> None:
    """Refuse a write to a table the current component may not reach (issue #362).

    A write on a tenant connection is the engine's unless the code declared
    another component; on a plain connection only a declared component is
    checked.
    """
    component = current_component()
    if component is None and isinstance(connection, TenantConnection):
        component = Component.ENGINE
    check_component_access([table.name], component)


def _resolve_tenant(connection: Any, table: Table, tenant_id: UUID | str | None) -> UUID | None:
    """The tenant a write on ``table`` is confined to (``None`` for global tables).

    Every write resolves its tenant first, so the component check runs here.
    """
    _check_component(connection, table)
    scoped = connection.tenant_id if isinstance(connection, TenantConnection) else None
    wanted = UUID(str(tenant_id)) if tenant_id is not None else None
    if wanted is not None and scoped is not None and wanted != scoped:
        raise TenantScopeError(f"write to {table.name} names another tenant than its connection")
    if table.tenant_column is None:
        return None
    resolved = wanted or scoped
    if resolved is None and table.name in NULLABLE_TENANT_TABLES:
        # An engine-wide row every tenant shares (``tenant_id IS NULL``),
        # written by platform code on a plain connection.
        return None
    if resolved is None:
        raise WriteError(f"{table.name} is a tenant table: pass a TenantConnection or tenant_id")
    return resolved


def _check_values(table: Table, values: Mapping[str, Any], op: str) -> None:
    for name, value in values.items():
        if name == table.tenant_column or name in table.fixed:
            raise WriteError(f"{table.name}.{name} is set by the write layer, omit it")
        table.column(name)
        if isinstance(value, Predicate):
            raise WriteError(f"{type(value).__name__} is a predicate, not a value")
        if isinstance(value, Expr):
            if op not in value.allowed:
                raise WriteError(f"{type(value).__name__} cannot be used in an {op}")
            for column in value.columns():
                table.column(column)


def _check_where(table: Table, where: Where) -> None:
    for key, value in where.items():
        if isinstance(key, tuple):
            if not isinstance(value, InRows):
                raise WriteError(f"a column tuple {key!r} takes InRows")
            for column in key:
                table.column(column)
            value.check_width(len(key))
            continue
        table.column(key)
        if isinstance(value, InRows):
            raise WriteError("InRows is keyed by a tuple of columns")
        if isinstance(value, Expr):
            raise WriteError(f"{type(value).__name__} is a value, not a predicate")
        if isinstance(value, Predicate):
            for column in value.columns():
                table.column(column)


def _confined(table: Table, where: Where) -> dict[WhereKey, Any]:
    """``where`` within the rows ``table`` stands for (:attr:`Table.fixed`)."""
    condition: dict[WhereKey, Any] = {**where}
    for column, value in table.fixed.items():
        if condition.setdefault(column, value) != value:
            raise WriteError(f"{table.name}.{column} is set by the write layer, omit it")
    return condition


def _key_of(row: Mapping[str, Any], columns: Sequence[str]) -> tuple[str, ...]:
    return tuple(str(row.get(column)) for column in columns)


def _key_where(table: Table, key: Any) -> dict[WhereKey, Any]:
    if isinstance(key, Mapping):
        if set(key) != set(table.key):
            raise WriteError(f"{table.name} is keyed by {', '.join(table.key)}")
        return {str(name): value for name, value in key.items()}
    if len(table.key) == 1:
        return {table.key[0]: key}
    values = tuple(key)
    if len(values) != len(table.key):
        raise WriteError(f"{table.name} is keyed by {', '.join(table.key)}")
    return {name: value for name, value in zip(table.key, values, strict=True)}  # noqa: C416 widens the key type


def _with_key(table: Table, key: Any, where: Where | None) -> dict[WhereKey, Any]:
    condition = _key_where(table, key)
    condition.update((where or {}).items())
    return condition


def _pair(
    old_rows: Sequence[dict[str, Any]], new_rows: Sequence[dict[str, Any]], key: Sequence[str]
) -> list[RowChange]:
    old_by_key = {_key_of(row, key): row for row in old_rows}
    return [RowChange(old_by_key.get(_key_of(row, key)), row) for row in new_rows]


# ---------------------------------------------------------------------------
# Hook firing
# ---------------------------------------------------------------------------
class _Hooks:
    """The hooks of one write call: which apply to the tenant, and firing them."""

    __slots__ = ("_connection", "_enabled", "_op", "_raw", "_table", "_tenant", "active")

    def __init__(
        self,
        connection: Any,
        table: Table,
        tenant: UUID | None,
        op: WriteOp,
        *,
        enabled: frozenset[str] | None,
        raw: bool,
    ) -> None:
        if tenant is not None and not isinstance(connection, TenantConnection):
            connection = TenantConnection(connection, tenant)  # hooks never get it unscoped
            connection.enabled_modules_memo = enabled  # memoized for this call only
        self._connection = connection
        self._table = table
        self._tenant = tenant
        self._op: WriteOp = op
        self._enabled = enabled
        self._raw = raw
        self.active = any(
            enabled is None or registration.module is None or registration.module in enabled
            for when in ("before", "after")
            for registration in write_hooks.registrations(table.name, when)
        )

    @classmethod
    async def open(
        cls,
        connection: Any,
        store: RowStore,
        table: Table,
        tenant: UUID | None,
        op: WriteOp,
        *,
        raw: bool = False,
    ) -> _Hooks:
        """The hooks for a write; loads the tenant's modules only for module hooks."""
        enabled: frozenset[str] | None = None
        if tenant is not None and write_hooks.modules(table.name):
            enabled = await store.enabled_modules(tenant)
        return cls(connection, table, tenant, op, enabled=enabled, raw=raw)

    def atomic(self, store: RowStore) -> AbstractAsyncContextManager[Any]:
        """What the write call runs in: a savepoint when a hook applies.

        A raising hook then undoes the statement even when the caller
        catches the error and goes on with its transaction. Without hooks
        there is no savepoint and no extra statement.
        """
        return store.savepoint() if self.active else store.atomic()

    async def fire(
        self,
        when: WriteWhen,
        changes: list[RowChange],
        assignments: dict[str, Any] | None = None,
    ) -> None:
        """Run the hooks at ``when`` (nothing when no row is affected)."""
        if not changes:
            return
        event = WriteEvent(
            table=self._table.name,
            op=self._op,
            when=when,
            changes=changes,
            connection=self._connection,
            tenant_id=self._tenant,
            entity=self._table.entity,
            raw=self._raw,
            assignments=assignments if assignments is not None else {},
        )
        await write_hooks.fire(event, enabled=self._enabled)


# ---------------------------------------------------------------------------
# Inserts
# ---------------------------------------------------------------------------
async def insert(
    connection: Any,
    table: Table,
    values: Mapping[str, Any],
    *,
    tenant_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Insert one row and return it as stored."""
    rows = await insert_many(connection, table, [values], tenant_id=tenant_id)
    return rows[0]


async def insert_many(
    connection: Any,
    table: Table,
    rows: Iterable[Mapping[str, Any]],
    *,
    tenant_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    """Insert rows with one multi-row statement per batch; return them as stored.

    A column missing from some rows takes its default there. Before hooks
    may change the values of the rows (``change.new``) before they are
    written.
    """
    pending = [dict(row) for row in rows]
    if not pending:
        return []
    tenant = _resolve_tenant(connection, table, tenant_id)
    store = store_for(connection)
    hooks = await _Hooks.open(connection, store, table, tenant, "insert")
    async with hooks.atomic(store):
        if hooks.active:
            changes = [RowChange(None, row) for row in pending]
            await hooks.fire("before", changes)
            pending = [dict(change.new or {}) for change in changes]
        for row in pending:
            _check_values(table, row, "insert")
        pending = [{**row, **table.fixed} for row in pending]
        stored = await store.insert_rows(table, tenant, pending)
        if hooks.active:
            await hooks.fire("after", [RowChange(None, row) for row in stored])
    return stored


# ---------------------------------------------------------------------------
# Upserts
# ---------------------------------------------------------------------------
async def upsert(
    connection: Any,
    table: Table,
    values: Mapping[str, Any],
    *,
    conflict: Sequence[str] | None,
    update: Sequence[str] | Mapping[str, Any] | None = None,
    conflict_where: Where | None = None,
    tenant_in_conflict: bool = True,
    tenant_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """Insert one row or resolve its conflict; see :func:`upsert_many`."""
    rows = await upsert_many(
        connection,
        table,
        [values],
        conflict=conflict,
        update=update,
        conflict_where=conflict_where,
        tenant_in_conflict=tenant_in_conflict,
        tenant_id=tenant_id,
    )
    return rows[0] if rows else None


def _conflict_target(
    table: Table, conflict: Sequence[str] | None, *, tenant_in_conflict: bool
) -> tuple[list[str] | None, list[str]]:
    """The ``ON CONFLICT`` columns (``None``: untargeted) and the natural key."""
    if conflict is None:
        return None, []
    keys = [identifier("conflict column", column) for column in conflict]
    if not keys:
        raise WriteError("an upsert needs its conflict columns (or conflict=None)")
    natural = [column for column in keys if column != table.tenant_column]
    for column in natural:
        table.column(column)
    if table.tenant_column is not None:
        if not tenant_in_conflict and table.tenant_column in keys:
            raise WriteError(
                f"tenant_in_conflict=False but the conflict names {table.tenant_column}"
            )
        if tenant_in_conflict and table.tenant_column not in keys:
            keys.insert(0, table.tenant_column)
    keys[1:1] = [column for column in table.fixed if column not in keys]
    return keys, natural


async def upsert_many(
    connection: Any,
    table: Table,
    rows: Iterable[Mapping[str, Any]],
    *,
    conflict: Sequence[str] | None,
    update: Sequence[str] | Mapping[str, Any] | None = None,
    conflict_where: Where | None = None,
    tenant_in_conflict: bool = True,
    tenant_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    """``INSERT ... ON CONFLICT``, one statement per batch; return the rows written.

    Args:
        connection: The caller's connection (normally ``tx.connection``).
        table: The table.
        rows: The rows to insert.
        conflict: The unique key; the tenant column is added for tenant
            tables. ``None`` is an untargeted ``ON CONFLICT DO NOTHING``:
            a row that violates any unique constraint is skipped
            (``update`` must be ``None``).
        update: The columns to overwrite from the proposed row
            (``EXCLUDED``), or a mapping of column to value or expression
            (:class:`Increment`, :class:`AddExcluded`, :data:`NOW`, ...);
            ``None`` means ``DO NOTHING``, and then only the inserted rows
            come back.
        conflict_where: Names a partial unique index by its predicate
            (``{"company_id": None}``, ``{"kind": "theme"}``, ``{"target":
            Like("theme/%")}``; literals only, Postgres infers the index).
        tenant_in_conflict: ``False`` for a unique key without the tenant
            column (a globally unique key such as a delivery id): the
            conflict target is ``conflict`` as given, and the ``DO UPDATE``
            only touches a conflicting row of the writing tenant (``WHERE
            <table>.tenant_id = $n``). A row conflicting with another
            tenant's row is neither inserted nor updated, and not returned.
        tenant_id: The tenant, when ``connection`` is not tenant-scoped.

    Before hooks see the existing row as ``old`` (``None`` when the row is
    new; always ``None`` for an untargeted upsert, which cannot know the
    conflicting constraint), the row proposed for insertion as ``new``, and
    the ``DO UPDATE SET`` as ``event.assignments``.
    """
    pending = [dict(row) for row in rows]
    if not pending:
        return []
    tenant = _resolve_tenant(connection, table, tenant_id)
    keys, natural = _conflict_target(table, conflict, tenant_in_conflict=tenant_in_conflict)
    assignments: dict[str, Any] = (
        {}
        if update is None
        else dict(update)
        if isinstance(update, Mapping)
        else dict.fromkeys(update, Excluded())
    )
    index_where = dict(conflict_where or {})
    if table.fixed and not tenant_in_conflict:
        raise WriteError(f"{table.name} has no key without the tenant")
    if keys is None and (assignments or index_where):
        raise WriteError("an untargeted upsert (conflict=None) can only DO NOTHING")
    _check_values(table, assignments, "upsert")
    check_index_where(table, index_where)
    store = store_for(connection)
    hooks = await _Hooks.open(connection, store, table, tenant, "upsert")
    async with hooks.atomic(store):
        old_rows: list[dict[str, Any]] = []
        if hooks.active:
            if keys is not None:
                old_rows = await store.select_conflicting(
                    table, tenant, natural, pending, _confined(table, index_where)
                )
            old_by_key = {_key_of(row, natural): row for row in old_rows}
            changes = [
                RowChange(old_by_key.get(_key_of(row, natural)) if keys else None, row)
                for row in pending
            ]
            await hooks.fire("before", changes, assignments)
            pending = [dict(change.new or {}) for change in changes]
            if keys is None and assignments:
                raise WriteError("an untargeted upsert (conflict=None) can only DO NOTHING")
            _check_values(table, assignments, "upsert")
        for row in pending:
            _check_values(table, row, "insert")
        pending = [{**row, **table.fixed} for row in pending]
        plan = Upsert(
            target=keys,
            assignments=assignments,
            index_where=index_where,
            tenant_guard=not tenant_in_conflict,
        )
        stored = await store.upsert_rows(table, tenant, pending, plan)
        if hooks.active:
            after = (
                _pair(old_rows, stored, natural)
                if keys is not None
                else [RowChange(None, row) for row in stored]
            )
            await hooks.fire("after", after, dict(assignments))
    return stored


# ---------------------------------------------------------------------------
# Updates
# ---------------------------------------------------------------------------
async def update(
    connection: Any,
    table: Table,
    key: Any,
    values: Mapping[str, Any],
    *,
    where: Where | None = None,
    tenant_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """Update the row with ``key`` (and the extra ``where``); ``None`` if none matched."""
    condition = _with_key(table, key, where)
    rows = await update_where(connection, table, values, condition, tenant_id=tenant_id)
    return rows[0] if rows else None


async def update_where(
    connection: Any,
    table: Table,
    values: Mapping[str, Any],
    where: Where,
    *,
    tenant_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    """Set ``values`` on every row ``where`` matches (one statement); return them.

    Before hooks may add or change assignments through
    ``event.assignments`` (checked again afterwards); no hook fires when no
    row matches.
    """
    if not values:
        raise WriteError(f"an update of {table.name} needs at least one value")
    _check_values(table, values, "update")
    _check_where(table, where)
    where = _confined(table, where)
    tenant = _resolve_tenant(connection, table, tenant_id)
    store = store_for(connection)
    hooks = await _Hooks.open(connection, store, table, tenant, "update")
    assignments = dict(values)
    async with hooks.atomic(store):
        old_rows: list[dict[str, Any]] = []
        if hooks.active:
            old_rows = await store.select_locked(table, tenant, where)
            preview = [RowChange(row, {**row, **assignments}) for row in old_rows]
            await hooks.fire("before", preview, assignments)
            if not assignments:
                raise WriteError(f"an update of {table.name} needs at least one value")
            _check_values(table, assignments, "update")
        stored = await store.update_rows(table, tenant, assignments, where)
        if hooks.active:
            await hooks.fire("after", _pair(old_rows, stored, table.key), dict(assignments))
    return stored


# ---------------------------------------------------------------------------
# Deletes
# ---------------------------------------------------------------------------
async def delete(
    connection: Any,
    table: Table,
    key: Any,
    *,
    where: Where | None = None,
    tenant_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """Delete the row with ``key`` (and the extra ``where``); return it, or ``None``."""
    condition = _with_key(table, key, where)
    rows = await delete_where(connection, table, condition, tenant_id=tenant_id)
    return rows[0] if rows else None


async def delete_where(
    connection: Any,
    table: Table,
    where: Where,
    *,
    tenant_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    """Delete every row ``where`` matches (one statement); return the deleted rows."""
    _check_where(table, where)
    where = _confined(table, where)
    tenant = _resolve_tenant(connection, table, tenant_id)
    store = store_for(connection)
    hooks = await _Hooks.open(connection, store, table, tenant, "delete")
    async with hooks.atomic(store):
        if hooks.active:
            old_rows = await store.select_locked(table, tenant, where, delete=True)
            await hooks.fire("before", [RowChange(row, None) for row in old_rows])
        stored = await store.delete_rows(table, tenant, where)
        if hooks.active:
            await hooks.fire("after", [RowChange(row, None) for row in stored])
    return stored


# ---------------------------------------------------------------------------
# The escape hatch
# ---------------------------------------------------------------------------
async def raw_write(
    connection: Any,
    table: Table,
    sql: str,
    *args: Any,
    op: WriteOp,
    pre_read: Where | None = None,
    tenant_id: UUID | str | None = None,
    all_tenants: bool = False,
) -> list[dict[str, Any]]:
    """Run a write the API cannot express, still firing ``table``'s hooks.

    For statements such as ``INSERT ... SELECT``, a queue claim with ``FOR
    UPDATE SKIP LOCKED`` or a retention purge. ``sql`` writes ``table``
    (``op`` says how) and is bound like any statement, so the tenant guard
    of a :class:`~erp_core.data.TenantConnection` still checks it. Returns
    the rows the statement returns (none without ``RETURNING``).

    When the table has hooks, ``sql`` must end in ``RETURNING *`` and:

    - ``op="update"`` / ``"delete"`` must pass ``pre_read``, the predicate
      selecting the rows it may touch: they are read locked (``FOR NO KEY
      UPDATE``, ``FOR UPDATE`` for a delete) and
      the before hooks get them as ``old`` (``new`` is ``None``) before the
      statement runs; after hooks pair them with the returned rows. The
      pre-read, the hooks and the statement run inside a savepoint, so the
      lock holds until the statement even on an autocommit connection, and
      a raising hook undoes the statement even if the caller catches the
      error;
    - ``op="insert"`` (``INSERT ... SELECT``): the inserted rows are only
      known once the statement ran, so the statement runs inside a
      savepoint, then the before hooks get ``RowChange(None, row)`` for
      each returned row, then the after hooks the same. "Before" here
      means before the write can commit: a raising hook rolls the
      savepoint back, so the rows are gone even if the caller catches the
      error. Changing ``new`` in such a before hook does nothing;
    - ``op="upsert"`` must pass ``pre_read`` too (the rows it may
      conflict with, read ``FOR NO KEY UPDATE``); the statement runs inside a
      savepoint and the before hooks then get ``RowChange(old, row)`` per
      returned row, ``old`` being the pre-read row with the same key or
      ``None`` for an inserted row: the shape of a typed upsert's after
      event, since the proposed rows of raw SQL are unknown. After hooks
      get the same pairs.

    ``all_tenants=True`` is platform work across every tenant in one
    statement (disabling a module everywhere): only on a plain connection
    (never a :class:`~erp_core.data.TenantConnection`), only for a tenant
    table, and without ``tenant_id``. No tenant is resolved; ``pre_read``
    reads the matching rows of every tenant locked, and the hooks
    fire once per tenant with that tenant's rows, each event on a
    :class:`~erp_core.data.TenantConnection` scoped to it (module hooks
    follow that tenant's enabled modules, read once per tenant before the
    statement and used for both phases: a statement that disables the
    hook's own module still fires that tenant's after hooks). An
    ``insert`` (and an ``upsert`` row with no pre-read row) learns its
    tenants only after the statement, so their enablement is read then.

    Every call site is allow-listed with a reason in
    ``tools/ci/raw_write_allowlist.toml``.
    """
    if all_tenants:
        return await _raw_write_all_tenants(
            connection, table, sql, args, op=op, pre_read=pre_read, tenant_id=tenant_id
        )
    tenant = _resolve_tenant(connection, table, tenant_id)
    store = store_for(connection)
    hooks = await _Hooks.open(connection, store, table, tenant, op, raw=True)
    if not hooks.active:
        return await store.run_raw(sql, args)
    if not _RETURNING_ALL.search(sql):
        raise WriteError(f"{table.name} has write hooks: the raw statement must RETURNING *")
    if op == "insert":
        async with store.savepoint():
            stored = await store.run_raw(sql, args)
            await hooks.fire("before", [RowChange(None, dict(row)) for row in stored])
            await hooks.fire("after", [RowChange(None, row) for row in stored])
        return stored
    if pre_read is None:
        raise WriteError(f"{table.name} has write hooks: a raw {op} needs pre_read")
    _check_where(table, pre_read)
    pre_read = _confined(table, pre_read)
    # The pre-read lock lives as long as the savepoint: on an autocommit
    # connection it would otherwise be released before the statement runs.
    if op == "upsert":
        async with store.savepoint():
            old_rows = await store.select_locked(table, tenant, pre_read)
            stored = await store.run_raw(sql, args)
            await hooks.fire("before", _pair(old_rows, [dict(row) for row in stored], table.key))
            await hooks.fire("after", _pair(old_rows, stored, table.key))
        return stored
    async with store.savepoint():
        old_rows = await store.select_locked(table, tenant, pre_read, delete=op == "delete")
        await hooks.fire("before", [RowChange(row, None) for row in old_rows])
        stored = await store.run_raw(sql, args)
        after = (
            [RowChange(row, None) for row in stored]
            if op == "delete"
            else _pair(old_rows, stored, table.key)
        )
        await hooks.fire("after", after)
    return stored


def _by_tenant(table: Table, rows: Sequence[dict[str, Any]]) -> dict[UUID, list[dict[str, Any]]]:
    """``rows`` grouped by their tenant column, in first-seen order."""
    column = str(table.tenant_column)
    grouped: dict[UUID, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(UUID(str(row[column])), []).append(row)
    return grouped


#: What a per-tenant event carries: the rows as ``old``, as ``new``, or paired.
type _Shape = Literal["old", "new", "pairs"]


class _PerTenant:
    """Fires a cross-tenant raw write's hooks once per tenant (see :func:`raw_write`).

    A tenant's hook set is opened once (its enablement read once) and used
    for the before and the after phase. Opening it again after the
    statement would see the statement's own effect: disabling a module on
    ``meta.tenant_module`` must still fire that module's after hooks, as
    the enablement the write started from decides which hooks apply.
    """

    __slots__ = ("_connection", "_hooks", "_old", "_op", "_store", "_table")

    def __init__(self, connection: Any, store: RowStore, table: Table, op: WriteOp) -> None:
        self._connection = connection
        self._store = store
        self._table = table
        self._op: WriteOp = op
        self._old: dict[UUID, list[dict[str, Any]]] = {}
        self._hooks: dict[UUID, _Hooks] = {}

    async def _hooks_of(self, tenant: UUID) -> _Hooks:
        hooks = self._hooks.get(tenant)
        if hooks is None:
            hooks = await _Hooks.open(
                self._connection, self._store, self._table, tenant, self._op, raw=True
            )
            self._hooks[tenant] = hooks
        return hooks

    async def pre_read(self, where: Where) -> list[dict[str, Any]]:
        """Lock and remember the rows of every tenant ``where`` matches.

        Their hook sets are opened here, before the statement runs.
        """
        rows = await self._store.select_locked_all_tenants(
            self._table, where, delete=self._op == "delete"
        )
        self._old = _by_tenant(self._table, rows)
        for tenant in self._old:
            await self._hooks_of(tenant)
        return rows

    async def fire(self, when: WriteWhen, rows: Sequence[dict[str, Any]], shape: _Shape) -> None:
        """Fire ``when`` per tenant of ``rows``: ``old`` rows, ``new`` rows or pairs."""
        for tenant, tenant_rows in _by_tenant(self._table, rows).items():
            hooks = await self._hooks_of(tenant)
            if not hooks.active:
                continue
            if shape == "old":
                changes = [RowChange(row, None) for row in tenant_rows]
            elif shape == "new":
                changes = [RowChange(None, dict(row)) for row in tenant_rows]
            else:
                changes = _pair(self._old.get(tenant, []), tenant_rows, self._table.key)
            await hooks.fire(when, changes)


async def _raw_write_all_tenants(
    connection: Any,
    table: Table,
    sql: str,
    args: Sequence[Any],
    *,
    op: WriteOp,
    pre_read: Where | None,
    tenant_id: UUID | str | None,
) -> list[dict[str, Any]]:
    """:func:`raw_write` across every tenant: the hooks fire once per tenant."""
    if isinstance(connection, TenantConnection):
        raise TenantScopeError(
            f"a raw write to every tenant of {table.name} needs a plain connection"
        )
    if table.tenant_column is None:
        raise WriteError(f"{table.name} has no tenant column: all_tenants is for tenant tables")
    if tenant_id is not None:
        raise WriteError("a raw write to every tenant takes no tenant_id")
    _check_component(connection, table)
    store = store_for(connection)
    if not write_hooks.has_hooks(table.name):
        return await store.run_raw(sql, args)
    if not _RETURNING_ALL.search(sql):
        raise WriteError(f"{table.name} has write hooks: the raw statement must RETURNING *")
    hooks = _PerTenant(connection, store, table, op)
    if op == "insert":
        async with store.savepoint():
            stored = await store.run_raw(sql, args)
            await hooks.fire("before", stored, "new")
            await hooks.fire("after", stored, "new")
        return stored
    if pre_read is None:
        raise WriteError(f"{table.name} has write hooks: a raw {op} needs pre_read")
    _check_where(table, pre_read)
    if op == "upsert":
        async with store.savepoint():
            await hooks.pre_read(pre_read)
            stored = await store.run_raw(sql, args)
            await hooks.fire("before", stored, "pairs")
            await hooks.fire("after", stored, "pairs")
        return stored
    async with store.savepoint():
        old_rows = await hooks.pre_read(pre_read)
        await hooks.fire("before", old_rows, "old")
        stored = await store.run_raw(sql, args)
        await hooks.fire("after", stored, "old" if op == "delete" else "pairs")
    return stored
