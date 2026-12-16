"""The single write path: every INSERT, UPDATE and DELETE goes through here (issue #356).

Kernel, API, worker, platform, CLI and module code never write SQL for a
write. They describe the table once (:class:`Table`: name, writable
columns, key, tenant column) and call one of:

- :func:`insert` / :func:`insert_many` — ``INSERT ... RETURNING *``, one
  multi-row statement per batch;
- :func:`update` (one row by key) / :func:`update_where` (every row a
  predicate matches) — ``UPDATE ... RETURNING *``;
- :func:`delete` / :func:`delete_where` — ``DELETE ... RETURNING *``;
- :func:`upsert` / :func:`upsert_many` — ``INSERT ... ON CONFLICT``;
- :func:`raw_write` — the one escape hatch for statements the API cannot
  express (``INSERT ... SELECT``, a queue claim, a retention purge). Every
  use is allow-listed with a reason (``tools/ci/raw_write_allowlist.toml``).

The layer builds the statement itself: identifiers come only from the
:class:`Table` (validated, quoted), values are always bound parameters, and
for a tenant table it injects the tenant column (``tenant_id = $n`` in the
``WHERE``, the tenant value in every inserted row) from the connection's
tenant. Writes therefore still pass the runtime tenant guard of
:class:`~erp_core.data.TenantConnection`.

Around every statement it fires the table's write hooks
(:mod:`erp_core.data.write_hooks`) inside the caller's transaction. A table
without hooks pays nothing: no pre-read, one statement per batch. With
hooks, the old rows come from one ``SELECT ... FOR UPDATE`` per batch.

Values are plain Python values (bound as parameters) or one of the closed
set of expressions below; ``WHERE`` predicates are a mapping of column to
value (``=``; ``None`` is ``IS NULL``) or to a comparison (:class:`In`,
:class:`NotIn`, :class:`Ne`, :class:`Lt`, :class:`Le`, :class:`Gt`,
:class:`Ge`)::

    ORDER = Table("sales.sales_order", columns=("status", "grand_total"))

    row = await insert(tx.connection, ORDER, {"status": "draft", "grand_total": 0})
    await update(tx.connection, ORDER, row["id"], {"status": "open", "modified_at": NOW})
    await delete_where(tx.connection, ORDER, {"status": In(["void", "draft"])})
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any, Final, override
from uuid import UUID

from erp_core.data.connection import TenantConnection, TenantScopeError
from erp_core.data.tenant_sql import is_tenant_table
from erp_core.data.write_hooks import RowChange, WriteEvent, WriteOp, WriteWhen, write_hooks

__all__ = [
    "DEFAULT",
    "NOW",
    "AddExcluded",
    "Cast",
    "Default",
    "Excluded",
    "Expr",
    "Ge",
    "Gt",
    "In",
    "Increment",
    "JsonbMerge",
    "Le",
    "Lt",
    "Ne",
    "NotIn",
    "Now",
    "Table",
    "WriteError",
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

_IDENTIFIER: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

#: Bound parameters per statement (Postgres allows 65535; asyncpg 32767).
MAX_PARAMS: Final = 32_000

#: Types an explicit :class:`Cast` may name.
_CAST_TYPES: Final = frozenset(
    {
        "bigint",
        "boolean",
        "date",
        "integer",
        "interval",
        "jsonb",
        "numeric",
        "smallint",
        "text",
        "text[]",
        "timestamptz",
        "uuid",
        "uuid[]",
    }
)

_UNSET: Final = object()


class WriteError(RuntimeError):
    """A write the layer refuses to build (a programming error, never user input)."""


def _identifier(kind: str, value: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.match(value) is None:
        raise WriteError(f"invalid SQL identifier for {kind}: {value!r}")
    return value


class Table:
    """A table the write layer may write: the only source of identifiers.

    ``columns`` are the writable columns (the key and tenant columns are
    implied). ``key`` identifies a row (pairs old and new rows for hooks,
    addresses :func:`update` / :func:`delete`). ``tenant_column`` is
    ``"tenant_id"`` for tenant tables and ``None`` for global ones; it
    defaults from :func:`erp_core.data.is_tenant_table`.
    """

    __slots__ = ("columns", "key", "name", "qualified", "tenant_column")

    def __init__(
        self,
        name: str,
        *,
        columns: Iterable[str],
        key: Sequence[str] = ("id",),
        tenant_column: Any = _UNSET,
    ) -> None:
        schema, dot, relation = name.partition(".")
        if not dot:
            raise WriteError(f"a table is named 'schema.table', got {name!r}")
        _identifier("schema", schema)
        _identifier("table", relation)
        if tenant_column is _UNSET:
            tenant_column = "tenant_id" if is_tenant_table(name.lower()) else None
        if tenant_column is not None:
            _identifier("tenant column", tenant_column)
        if not key:
            raise WriteError(f"table {name} needs a key")
        self.name: str = name
        self.qualified: str = f'"{schema}"."{relation}"'
        self.key: tuple[str, ...] = tuple(_identifier("key column", column) for column in key)
        self.tenant_column: str | None = tenant_column
        declared = {_identifier("column", column) for column in columns}
        self.columns: frozenset[str] = frozenset(declared | set(self.key))

    def __repr__(self) -> str:
        return f"Table({self.name!r})"

    def column(self, name: str) -> str:
        """``name`` quoted, if it is a declared column (or the tenant column)."""
        if name not in self.columns and name != self.tenant_column:
            raise WriteError(f"{self.name} has no writable column {name!r}")
        return f'"{name}"'


# ---------------------------------------------------------------------------
# Value expressions and predicates (a closed set; never caller SQL)
# ---------------------------------------------------------------------------
class _Binder:
    """Collects bound parameters and hands out their ``$n`` placeholders."""

    __slots__ = ("params",)

    def __init__(self) -> None:
        self.params: list[Any] = []

    def __call__(self, value: Any) -> str:
        self.params.append(value)
        return f"${len(self.params)}"


class Expr:
    """A value the layer renders as SQL instead of binding it as is."""

    __slots__ = ()

    #: Where the expression may appear: "insert", "update", "upsert".
    allowed: frozenset[str] = frozenset({"insert", "update", "upsert"})

    def render(self, target: str, column: str, bind: _Binder) -> str:
        """SQL for the value of ``column`` (``target`` is its qualified reference)."""
        raise NotImplementedError

    def _state(self) -> tuple[Any, ...]:
        names: tuple[str, ...] = tuple(self.__slots__)
        return tuple(getattr(self, name) for name in names)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Expr)
            and type(self) is type(other)
            and self._state() == other._state()
        )

    def __hash__(self) -> int:
        return hash((type(self), *self._state()))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(map(repr, self._state()))})"


class Now(Expr):
    """``now()``: the transaction timestamp."""

    __slots__ = ()

    @override
    def render(self, target: str, column: str, bind: _Binder) -> str:
        return "now()"


class Default(Expr):
    """``DEFAULT``: the column default (inserts only)."""

    __slots__ = ()
    allowed = frozenset({"insert"})

    @override
    def render(self, target: str, column: str, bind: _Binder) -> str:
        return "DEFAULT"


class Cast(Expr):
    """A bound value with an explicit type: ``$n::type``."""

    __slots__ = ("type", "value")

    def __init__(self, value: Any, type_: str) -> None:
        if type_ not in _CAST_TYPES:
            raise WriteError(f"unsupported cast type {type_!r}")
        self.value = value
        self.type = type_

    @override
    def render(self, target: str, column: str, bind: _Binder) -> str:
        return f"{bind(self.value)}::{self.type}"


class Increment(Expr):
    """``column + $n``: add to the current value (updates only)."""

    __slots__ = ("by",)
    allowed = frozenset({"update", "upsert"})

    def __init__(self, by: Any = 1) -> None:
        self.by = by

    @override
    def render(self, target: str, column: str, bind: _Binder) -> str:
        return f"{target} + {bind(self.by)}"


class JsonbMerge(Expr):
    """``COALESCE(column, '{}') || $n::jsonb``: merge keys into a JSON object."""

    __slots__ = ("value",)
    allowed = frozenset({"update", "upsert"})

    def __init__(self, value: Mapping[str, Any] | str) -> None:
        self.value = value if isinstance(value, str) else json.dumps(dict(value), default=str)

    @override
    def render(self, target: str, column: str, bind: _Binder) -> str:
        return f"COALESCE({target}, '{{}}'::jsonb) || {bind(self.value)}::jsonb"


class Excluded(Expr):
    """``EXCLUDED.column``: the value proposed for insertion (upsert updates)."""

    __slots__ = ()
    allowed = frozenset({"upsert"})

    @override
    def render(self, target: str, column: str, bind: _Binder) -> str:
        return f'EXCLUDED."{column}"'


class AddExcluded(Expr):
    """``column + EXCLUDED.column``: accumulate on conflict (upsert updates)."""

    __slots__ = ()
    allowed = frozenset({"upsert"})

    @override
    def render(self, target: str, column: str, bind: _Binder) -> str:
        return f'{target} + EXCLUDED."{column}"'


#: Shared instances for the argument-less expressions.
NOW: Final = Now()
DEFAULT: Final = Default()


class _Predicate:
    """A ``WHERE`` comparison on one column."""

    __slots__ = ("value",)
    operator: str = "="

    def __init__(self, value: Any) -> None:
        self.value = value

    def render(self, column: str, bind: _Binder) -> str:
        return f"{column} {self.operator} {bind(self.value)}"

    def matches(self, current: Any) -> bool:  # pragma: no cover - overridden
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.value!r})"


class In(_Predicate):
    """``column = ANY($n)``: the value is one of a list."""

    __slots__ = ()

    def __init__(self, values: Iterable[Any]) -> None:
        super().__init__(list(values))

    @override
    def render(self, column: str, bind: _Binder) -> str:
        return f"{column} = ANY({bind(self.value)})"


class NotIn(_Predicate):
    """``NOT (column = ANY($n))``: the value is none of a list."""

    __slots__ = ()

    def __init__(self, values: Iterable[Any]) -> None:
        super().__init__(list(values))

    @override
    def render(self, column: str, bind: _Binder) -> str:
        return f"NOT ({column} = ANY({bind(self.value)}))"


class Ne(_Predicate):
    """``column IS DISTINCT FROM $n`` (``Ne(None)`` is ``IS NOT NULL``)."""

    __slots__ = ()

    @override
    def render(self, column: str, bind: _Binder) -> str:
        if self.value is None:
            return f"{column} IS NOT NULL"
        return f"{column} IS DISTINCT FROM {bind(self.value)}"


class Lt(_Predicate):
    """``column < $n``."""

    __slots__ = ()
    operator = "<"


class Le(_Predicate):
    """``column <= $n``."""

    __slots__ = ()
    operator = "<="


class Gt(_Predicate):
    """``column > $n``."""

    __slots__ = ()
    operator = ">"


class Ge(_Predicate):
    """``column >= $n``."""

    __slots__ = ()
    operator = ">="


type Where = Mapping[str, Any]


# ---------------------------------------------------------------------------
# Statement building
# ---------------------------------------------------------------------------
def _resolve_tenant(connection: Any, table: Table, tenant_id: UUID | str | None) -> UUID | None:
    """The tenant a write on ``table`` is confined to (``None`` for global tables)."""
    scoped = connection.tenant_id if isinstance(connection, TenantConnection) else None
    wanted = UUID(str(tenant_id)) if tenant_id is not None else None
    if wanted is not None and scoped is not None and wanted != scoped:
        raise TenantScopeError(f"write to {table.name} names another tenant than its connection")
    if table.tenant_column is None:
        return None
    resolved = wanted or scoped
    if resolved is None:
        raise WriteError(f"{table.name} is a tenant table: pass a TenantConnection or tenant_id")
    return resolved


def _where_sql(table: Table, where: Where, tenant: UUID | None, bind: _Binder) -> str:
    clauses: list[str] = []
    if table.tenant_column is not None:
        clauses.append(f'"{table.tenant_column}" = {bind(tenant)}')
    for name, value in where.items():
        column = table.column(name)
        if value is None:
            clauses.append(f"{column} IS NULL")
        elif isinstance(value, _Predicate):
            clauses.append(value.render(column, bind))
        elif isinstance(value, Expr):
            raise WriteError(f"{type(value).__name__} is a value, not a predicate")
        else:
            clauses.append(f"{column} = {bind(value)}")
    return " AND ".join(clauses) if clauses else "TRUE"


def _value_sql(name: str, value: Any, *, op: str, bind: _Binder, target: str) -> str:
    if isinstance(value, Expr):
        if op not in value.allowed:
            raise WriteError(f"{type(value).__name__} cannot be used in an {op}")
        return value.render(target, name, bind)
    if isinstance(value, _Predicate):
        raise WriteError(f"{type(value).__name__} is a predicate, not a value")
    return bind(value)


def _check_values(table: Table, values: Mapping[str, Any]) -> None:
    for name in values:
        if name == table.tenant_column:
            raise WriteError(f"{table.name}.{name} is set by the write layer, omit it")
        table.column(name)


def _assignments(table: Table, values: Mapping[str, Any], op: str, bind: _Binder) -> str:
    parts = []
    for name, value in values.items():
        column = table.column(name)
        target = column if op == "update" else f"{table.qualified}.{column}"
        parts.append(f"{column} = {_value_sql(name, value, op=op, bind=bind, target=target)}")
    return ", ".join(parts)


def _insert_columns(table: Table, rows: Sequence[Mapping[str, Any]]) -> list[str]:
    columns: dict[str, None] = {}
    for row in rows:
        _check_values(table, row)
        columns.update(dict.fromkeys(row))
    return list(columns)


def _chunks(rows: Sequence[dict[str, Any]], width: int) -> Iterator[Sequence[dict[str, Any]]]:
    size = max(1, MAX_PARAMS // max(1, width))
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def _insert_sql(
    table: Table,
    rows: Sequence[Mapping[str, Any]],
    *,
    columns: list[str],
    tenant: UUID | None,
    bind: _Binder,
    op: str,
) -> str:
    names = ([table.tenant_column] if table.tenant_column else []) + columns
    tuples = []
    for row in rows:
        items = [bind(tenant)] if table.tenant_column else []
        for name in columns:
            if name in row:
                items.append(_value_sql(name, row[name], op=op, bind=bind, target=""))
            else:
                items.append("DEFAULT")
        tuples.append(f"({', '.join(items)})")
    quoted = ", ".join(f'"{name}"' for name in names)
    return f"INSERT INTO {table.qualified} ({quoted}) VALUES {', '.join(tuples)}"  # noqa: S608 identifiers from the Table, values bound


def _key_of(row: Mapping[str, Any], columns: Sequence[str]) -> tuple[str, ...]:
    return tuple(str(row.get(column)) for column in columns)


def _key_where(table: Table, key: Any) -> dict[str, Any]:
    if isinstance(key, Mapping):
        if set(key) != set(table.key):
            raise WriteError(f"{table.name} is keyed by {', '.join(table.key)}")
        return dict(key)
    if len(table.key) == 1:
        return {table.key[0]: key}
    values = tuple(key)
    if len(values) != len(table.key):
        raise WriteError(f"{table.name} is keyed by {', '.join(table.key)}")
    return dict(zip(table.key, values, strict=True))


async def _fetch(connection: Any, sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
    return [dict(row) for row in await connection.fetch(sql, *params)]


async def _read_for_update(
    connection: Any, table: Table, where: Where, tenant: UUID | None
) -> list[dict[str, Any]]:
    bind = _Binder()
    condition = _where_sql(table, where, tenant, bind)
    sql = f"SELECT * FROM {table.qualified} WHERE {condition} FOR UPDATE"  # noqa: S608 identifiers from the Table, values bound
    return await _fetch(connection, sql, bind.params)


async def _fire(
    connection: Any,
    table: Table,
    changes: list[RowChange],
    *,
    op: WriteOp,
    when: WriteWhen,
    tenant: UUID | None,
    raw: bool = False,
) -> None:
    if not changes:
        return
    await write_hooks.fire(
        WriteEvent(
            table=table.name,
            op=op,
            when=when,
            changes=changes,
            connection=connection,
            tenant_id=tenant,
            raw=raw,
        )
    )


def _pair(
    old_rows: Sequence[dict[str, Any]], new_rows: Sequence[dict[str, Any]], key: Sequence[str]
) -> list[RowChange]:
    old_by_key = {_key_of(row, key): row for row in old_rows}
    return [RowChange(old_by_key.get(_key_of(row, key)), row) for row in new_rows]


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
    hooked = write_hooks.has_hooks(table.name)
    if hooked:
        changes = [RowChange(None, row) for row in pending]
        await _fire(connection, table, changes, op="insert", when="before", tenant=tenant)
        pending = [dict(change.new or {}) for change in changes]
    columns = _insert_columns(table, pending)
    stored: list[dict[str, Any]] = []
    for chunk in _chunks(pending, len(columns) + 1):
        bind = _Binder()
        sql = (
            _insert_sql(table, chunk, columns=columns, tenant=tenant, bind=bind, op="insert")
            + " RETURNING *"
        )
        stored.extend(await _fetch(connection, sql, bind.params))
    if hooked:
        await _fire(
            connection,
            table,
            [RowChange(None, row) for row in stored],
            op="insert",
            when="after",
            tenant=tenant,
        )
    return stored


# ---------------------------------------------------------------------------
# Upserts
# ---------------------------------------------------------------------------
async def upsert(
    connection: Any,
    table: Table,
    values: Mapping[str, Any],
    *,
    conflict: Sequence[str],
    update: Sequence[str] | Mapping[str, Any] | None = None,
    tenant_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """Insert one row or update the row it conflicts with; see :func:`upsert_many`."""
    rows = await upsert_many(
        connection, table, [values], conflict=conflict, update=update, tenant_id=tenant_id
    )
    return rows[0] if rows else None


async def upsert_many(
    connection: Any,
    table: Table,
    rows: Iterable[Mapping[str, Any]],
    *,
    conflict: Sequence[str],
    update: Sequence[str] | Mapping[str, Any] | None = None,
    tenant_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    """``INSERT ... ON CONFLICT (conflict) DO UPDATE``, one statement per batch.

    ``conflict`` names the unique key (the tenant column is added for tenant
    tables). ``update`` is the columns to overwrite from the proposed row
    (``EXCLUDED``), or a mapping of column to value or expression
    (:class:`Increment`, :class:`AddExcluded`, :data:`NOW`, ...); ``None``
    means ``DO NOTHING``, and then only the inserted rows come back.
    Before hooks see the existing row as ``old`` (``None`` when the row is
    new) and the values proposed for insertion as ``new``.
    """
    pending = [dict(row) for row in rows]
    if not pending:
        return []
    tenant = _resolve_tenant(connection, table, tenant_id)
    keys = [_identifier("conflict column", column) for column in conflict]
    if not keys:
        raise WriteError("an upsert needs its conflict columns")
    for column in keys:
        if column != table.tenant_column:
            table.column(column)
    natural = [column for column in keys if column != table.tenant_column]
    if table.tenant_column and table.tenant_column not in keys:
        keys.insert(0, table.tenant_column)
    assignments: dict[str, Any] = (
        {}
        if update is None
        else dict(update)
        if isinstance(update, Mapping)
        else dict.fromkeys(update, Excluded())
    )
    hooked = write_hooks.has_hooks(table.name)
    old_rows: list[dict[str, Any]] = []
    if hooked:
        old_rows = await _read_conflicting(connection, table, natural, pending, tenant)
        old_by_key = {_key_of(row, natural): row for row in old_rows}
        changes = [RowChange(old_by_key.get(_key_of(row, natural)), row) for row in pending]
        await _fire(connection, table, changes, op="upsert", when="before", tenant=tenant)
        pending = [dict(change.new or {}) for change in changes]
    columns = _insert_columns(table, pending)
    stored: list[dict[str, Any]] = []
    for chunk in _chunks(pending, len(columns) + 1 + len(assignments)):
        bind = _Binder()
        sql = _insert_sql(table, chunk, columns=columns, tenant=tenant, bind=bind, op="upsert")
        target = ", ".join(f'"{column}"' for column in keys)
        if assignments:
            sql += f" ON CONFLICT ({target}) DO UPDATE SET " + _assignments(
                table, assignments, "upsert", bind
            )
        else:
            sql += f" ON CONFLICT ({target}) DO NOTHING"
        stored.extend(await _fetch(connection, sql + " RETURNING *", bind.params))
    if hooked:
        await _fire(
            connection,
            table,
            _pair(old_rows, stored, natural),
            op="upsert",
            when="after",
            tenant=tenant,
        )
    return stored


async def _read_conflicting(
    connection: Any,
    table: Table,
    natural: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    tenant: UUID | None,
) -> list[dict[str, Any]]:
    """The existing rows ``rows`` conflict with, locked (one statement per batch)."""
    if not natural:
        return await _read_for_update(connection, table, {}, tenant)
    found: list[dict[str, Any]] = []
    for chunk in _chunks(list(map(dict, rows)), len(natural)):
        bind = _Binder()
        condition = _where_sql(table, {}, tenant, bind)
        columns = ", ".join(table.column(column) for column in natural)
        tuples = ", ".join(
            "(" + ", ".join(bind(row.get(column)) for column in natural) + ")" for row in chunk
        )
        sql = (
            f"SELECT * FROM {table.qualified} WHERE {condition}"  # noqa: S608 identifiers from the Table, values bound
            f" AND ({columns}) IN ({tuples}) FOR UPDATE"
        )
        found.extend(await _fetch(connection, sql, bind.params))
    return found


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
    condition = {**_key_where(table, key), **(where or {})}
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
    """Set ``values`` on every row ``where`` matches (one statement); return them."""
    if not values:
        raise WriteError(f"an update of {table.name} needs at least one value")
    _check_values(table, values)
    tenant = _resolve_tenant(connection, table, tenant_id)
    hooked = write_hooks.has_hooks(table.name)
    old_rows: list[dict[str, Any]] = []
    if hooked:
        old_rows = await _read_for_update(connection, table, where, tenant)
        preview = [RowChange(row, {**row, **values}) for row in old_rows]
        await _fire(connection, table, preview, op="update", when="before", tenant=tenant)
    bind = _Binder()
    assignments = _assignments(table, values, "update", bind)
    condition = _where_sql(table, where, tenant, bind)
    stored = await _fetch(
        connection,
        f"UPDATE {table.qualified} SET {assignments} WHERE {condition} RETURNING *",  # noqa: S608 identifiers from the Table, values bound
        bind.params,
    )
    if hooked:
        await _fire(
            connection,
            table,
            _pair(old_rows, stored, table.key),
            op="update",
            when="after",
            tenant=tenant,
        )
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
    condition = {**_key_where(table, key), **(where or {})}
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
    tenant = _resolve_tenant(connection, table, tenant_id)
    hooked = write_hooks.has_hooks(table.name)
    if hooked:
        old_rows = await _read_for_update(connection, table, where, tenant)
        await _fire(
            connection,
            table,
            [RowChange(row, None) for row in old_rows],
            op="delete",
            when="before",
            tenant=tenant,
        )
    bind = _Binder()
    condition = _where_sql(table, where, tenant, bind)
    sql = f"DELETE FROM {table.qualified} WHERE {condition} RETURNING *"  # noqa: S608 identifiers from the Table, values bound
    stored = await _fetch(connection, sql, bind.params)
    if hooked:
        await _fire(
            connection,
            table,
            [RowChange(row, None) for row in stored],
            op="delete",
            when="after",
            tenant=tenant,
        )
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
) -> list[dict[str, Any]]:
    """Run a write the API cannot express, still firing ``table``'s hooks.

    For statements such as ``INSERT ... SELECT``, a queue claim with ``FOR
    UPDATE SKIP LOCKED`` or a retention purge. ``sql`` writes ``table``
    (``op`` says how) and is bound like any statement, so the tenant guard
    of a :class:`~erp_core.data.TenantConnection` still checks it. When the
    table has hooks, ``sql`` must end in ``RETURNING *`` (the after hooks
    get the affected rows) and an update, upsert or delete must pass
    ``pre_read``, the predicate that selects the rows it may touch (read
    ``FOR UPDATE`` for the before hooks' ``old``). Returns the rows the
    statement returns (none without ``RETURNING``).

    Every call site is allow-listed with a reason in
    ``tools/ci/raw_write_allowlist.toml``.
    """
    tenant = _resolve_tenant(connection, table, tenant_id)
    if not write_hooks.has_hooks(table.name):
        return await _fetch(connection, sql, args)
    if not re.search(r"\bRETURNING\s+\*\s*;?\s*$", sql, re.IGNORECASE):
        raise WriteError(f"{table.name} has write hooks: the raw statement must RETURNING *")
    old_rows: list[dict[str, Any]] = []
    if op != "insert":
        if pre_read is None:
            raise WriteError(f"{table.name} has write hooks: a raw {op} needs pre_read")
        old_rows = await _read_for_update(connection, table, pre_read, tenant)
        before = [RowChange(row, None) for row in old_rows]
        await _fire(connection, table, before, op=op, when="before", tenant=tenant, raw=True)
    stored = await _fetch(connection, sql, args)
    after = (
        [RowChange(row, None) for row in stored]
        if op == "delete"
        else _pair(old_rows, stored, table.key)
    )
    await _fire(connection, table, after, op=op, when="after", tenant=tenant, raw=True)
    return stored
