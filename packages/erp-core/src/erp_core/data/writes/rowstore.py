"""Where the rows of a write live: Postgres, or the in-memory double.

:class:`RowStore` is the interface the write operations
(:mod:`erp_core.data.writes.operations`) talk to; :class:`SqlStore` builds
and runs the statements on the caller's connection. The double of
:mod:`erp_core.testing` subclasses :class:`RowStore`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from typing import Any, Final, override
from uuid import UUID

from erp_core.data.connection import TenantConnection
from erp_core.data.writes.expressions import (
    Binder,
    Expr,
    Like,
    Ne,
    Predicate,
    Where,
    WriteError,
)
from erp_core.data.writes.table import Table

__all__ = [
    "MAX_PARAMS",
    "RowStore",
    "SqlStore",
    "Upsert",
    "check_index_where",
    "columns_of",
    "index_predicate",
    "store_for",
    "where_sql",
]

#: Bound parameters per statement (Postgres allows 65535; asyncpg 32767).
MAX_PARAMS: Final = 32_000


class Upsert:
    """How an upsert resolves a conflict (built and validated by the operations).

    ``target`` is the conflict columns (the tenant column included unless
    the caller opted out), ``None`` for an untargeted ``ON CONFLICT DO
    NOTHING``. ``index_where`` names a partial unique index.
    ``tenant_guard`` adds ``WHERE <table>.<tenant column> = $n`` to the ``DO
    UPDATE`` when the target omits the tenant column, so a row of another
    tenant is never updated.
    """

    __slots__ = ("assignments", "index_where", "target", "tenant_guard")

    def __init__(
        self,
        *,
        target: Sequence[str] | None,
        assignments: Mapping[str, Any],
        index_where: Where,
        tenant_guard: bool,
    ) -> None:
        self.target = tuple(target) if target is not None else None
        self.assignments = dict(assignments)
        self.index_where = dict(index_where)
        self.tenant_guard = tenant_guard


class RowStore:
    """Where the rows of a write live; the write functions own the hook logic.

    :class:`SqlStore` runs statements on a (tenant-scoped) connection. The
    in-memory double (:class:`erp_core.testing.InMemoryTables`) subclasses
    this so module unit tests get the same validation, tenant injection and
    hook semantics without Postgres: pass it (or a ``TenantConnection``
    around it) wherever a connection goes.
    """

    async def select_locked(
        self, table: Table, tenant: UUID | None, where: Where, *, delete: bool = False
    ) -> list[dict[str, Any]]:
        """The rows ``where`` matches, locked for the rest of the transaction.

        An update locks them ``FOR NO KEY UPDATE``, the lock its own
        ``UPDATE`` takes, so a foreign-key insert referencing them (``KEY
        SHARE``) is not blocked; a ``delete`` locks them ``FOR UPDATE``.
        """
        raise NotImplementedError

    async def select_locked_all_tenants(
        self, table: Table, where: Where, *, delete: bool = False
    ) -> list[dict[str, Any]]:
        """The rows of every tenant ``where`` matches, locked (cross-tenant raw writes)."""
        raise NotImplementedError

    async def select_conflicting(
        self,
        table: Table,
        tenant: UUID | None,
        natural: Sequence[str],
        rows: Sequence[Mapping[str, Any]],
        conflict_where: Where,
    ) -> list[dict[str, Any]]:
        """The tenant's rows whose ``natural`` key equals one of ``rows``', locked."""
        raise NotImplementedError

    async def insert_rows(
        self, table: Table, tenant: UUID | None, rows: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        """Insert ``rows``; return them as stored."""
        raise NotImplementedError

    async def upsert_rows(
        self,
        table: Table,
        tenant: UUID | None,
        rows: Sequence[Mapping[str, Any]],
        upsert: Upsert,
    ) -> list[dict[str, Any]]:
        """Insert ``rows`` or resolve their conflicts as ``upsert`` says; return what changed."""
        raise NotImplementedError

    async def update_rows(
        self, table: Table, tenant: UUID | None, values: Mapping[str, Any], where: Where
    ) -> list[dict[str, Any]]:
        """Apply ``values`` to the rows ``where`` matches; return them."""
        raise NotImplementedError

    async def delete_rows(
        self, table: Table, tenant: UUID | None, where: Where
    ) -> list[dict[str, Any]]:
        """Delete the rows ``where`` matches; return them."""
        raise NotImplementedError

    async def run_raw(self, sql: str, args: Sequence[Any]) -> list[dict[str, Any]]:
        """Run a raw write statement (:func:`~erp_core.data.raw_write`)."""
        raise NotImplementedError

    async def enabled_modules(self, tenant: UUID) -> frozenset[str] | None:
        """The modules ``tenant`` has enabled (``None``: treat every module as enabled)."""
        raise NotImplementedError

    def atomic(self) -> AbstractAsyncContextManager[Any]:
        """Wraps one write call no hook applies to: undo its partial changes when it raises.

        Postgres needs nothing here (a failed statement aborts the caller's
        transaction); the double restores its rows. A write with hooks runs
        in :meth:`savepoint` instead.
        """
        return nullcontext()

    def savepoint(self) -> AbstractAsyncContextManager[Any]:
        """A nested transaction: everything inside rolls back if it raises."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# SQL building
# ---------------------------------------------------------------------------
def where_sql(
    table: Table, where: Where, tenant: UUID | None, bind: Binder, *, all_tenants: bool = False
) -> str:
    """The ``WHERE`` of a statement: the tenant first (unless ``all_tenants``), then every entry."""
    clauses: list[str] = []
    if table.tenant_column is not None and not all_tenants:
        if tenant is None:
            # Engine-wide rows of a nullable-tenant table (see _resolve_tenant).
            clauses.append(f'"{table.tenant_column}" IS NULL')
        else:
            clauses.append(f'"{table.tenant_column}" = {bind(tenant)}')
    for key, value in where.items():
        column = (
            "(" + ", ".join(table.column(name) for name in key) + ")"
            if isinstance(key, tuple)
            else table.column(key)
        )
        if value is None:
            clauses.append(f"{column} IS NULL")
        elif isinstance(value, Predicate):
            clauses.append(value.render(column, bind))
        else:
            clauses.append(f"{column} = {bind(value)}")
    return " AND ".join(clauses) if clauses else "TRUE"


def _value_sql(value: Any, bind: Binder) -> str:
    """An inserted value: bound, or an insert expression (which reads no column)."""
    return value.render("", bind) if isinstance(value, Expr) else bind(value)


def _set_sql(table: Table, values: Mapping[str, Any], *, qualifier: str, bind: Binder) -> str:
    parts = []
    for name, value in values.items():
        column = table.column(name)
        rendered = value.render(name, bind, qualifier) if isinstance(value, Expr) else bind(value)
        parts.append(f"{column} = {rendered}")
    return ", ".join(parts)


def _insert_sql(
    table: Table,
    rows: Sequence[Mapping[str, Any]],
    *,
    columns: list[str],
    tenant: UUID | None,
    bind: Binder,
) -> str:
    names = ([table.tenant_column] if table.tenant_column else []) + columns
    tuples = []
    for row in rows:
        items = [bind(tenant)] if table.tenant_column else []
        items.extend(_value_sql(row[name], bind) if name in row else "DEFAULT" for name in columns)
        tuples.append(f"({', '.join(items)})")
    quoted = ", ".join(f'"{name}"' for name in names)
    return f"INSERT INTO {table.qualified} ({quoted}) VALUES {', '.join(tuples)}"  # noqa: S608 identifiers from the Table, values bound


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise WriteError(f"an index predicate takes text, int or bool literals, not {value!r}")


def check_index_where(table: Table, where: Where) -> None:
    """Refuse a partial-index predicate that is not columns against literals."""
    for key, value in where.items():
        if isinstance(key, tuple):
            raise WriteError("an index predicate names single columns")
        table.column(key)
        if value is None or (isinstance(value, Ne) and value.value is None):
            continue
        if isinstance(value, Like):
            _literal(value.value)
        elif isinstance(value, Predicate | Expr):
            raise WriteError(f"an index predicate cannot use {type(value).__name__}")
        else:
            _literal(value)


def index_predicate(table: Table, where: Where) -> str:
    """The ``WHERE`` of a partial unique index, as literals (Postgres infers the index)."""
    check_index_where(table, where)
    clauses = []
    for key, value in where.items():
        column = table.column(str(key))
        if value is None:
            clauses.append(f"{column} IS NULL")
        elif isinstance(value, Ne):
            clauses.append(f"{column} IS NOT NULL")
        elif isinstance(value, Like):
            clauses.append(f"{column} LIKE {_literal(value.value)}")
        else:
            clauses.append(f"{column} = {_literal(value)}")
    return " AND ".join(clauses)


def columns_of(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every column any of ``rows`` sets, in first-seen order."""
    columns: dict[str, None] = {}
    for row in rows:
        columns.update(dict.fromkeys(row))
    return list(columns)


def _chunks[T](rows: Sequence[T], width: int) -> Iterator[Sequence[T]]:
    size = max(1, MAX_PARAMS // max(1, width))
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


# ---------------------------------------------------------------------------
# Postgres
# ---------------------------------------------------------------------------
class SqlStore(RowStore):
    """Rows in Postgres, through the caller's (tenant-guarded) connection."""

    __slots__ = ("_connection",)

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    async def _fetch(self, sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        return [dict(row) for row in await self._connection.fetch(sql, *params)]

    @override
    async def select_locked(
        self, table: Table, tenant: UUID | None, where: Where, *, delete: bool = False
    ) -> list[dict[str, Any]]:
        bind = Binder()
        condition = where_sql(table, where, tenant, bind)
        sql = f"SELECT * FROM {table.qualified} WHERE {condition} {_lock(delete=delete)}"  # noqa: S608 identifiers from the Table, values bound
        return await self._fetch(sql, bind.params)

    @override
    async def select_locked_all_tenants(
        self, table: Table, where: Where, *, delete: bool = False
    ) -> list[dict[str, Any]]:
        bind = Binder()
        condition = where_sql(table, where, None, bind, all_tenants=True)
        sql = f"SELECT * FROM {table.qualified} WHERE {condition} {_lock(delete=delete)}"  # noqa: S608 identifiers from the Table, values bound
        return await self._fetch(sql, bind.params)

    @override
    async def select_conflicting(
        self,
        table: Table,
        tenant: UUID | None,
        natural: Sequence[str],
        rows: Sequence[Mapping[str, Any]],
        conflict_where: Where,
    ) -> list[dict[str, Any]]:
        if not natural:
            return await self.select_locked(table, tenant, conflict_where)
        found: list[dict[str, Any]] = []
        columns = ", ".join(table.column(column) for column in natural)
        for chunk in _chunks(rows, len(natural)):
            bind = Binder()
            condition = where_sql(table, conflict_where, tenant, bind)
            tuples = ", ".join(
                "(" + ", ".join(bind(row.get(column)) for column in natural) + ")" for row in chunk
            )
            sql = (
                f"SELECT * FROM {table.qualified} WHERE {condition}"  # noqa: S608 identifiers from the Table, values bound
                f" AND ({columns}) IN ({tuples}) {_lock(delete=False)}"
            )
            found.extend(await self._fetch(sql, bind.params))
        return found

    @override
    async def insert_rows(
        self, table: Table, tenant: UUID | None, rows: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        columns = columns_of(rows)
        stored: list[dict[str, Any]] = []
        for chunk in _chunks(rows, len(columns) + 1):
            bind = Binder()
            sql = _insert_sql(table, chunk, columns=columns, tenant=tenant, bind=bind)
            stored.extend(await self._fetch(sql + " RETURNING *", bind.params))
        return stored

    @override
    async def upsert_rows(
        self,
        table: Table,
        tenant: UUID | None,
        rows: Sequence[Mapping[str, Any]],
        upsert: Upsert,
    ) -> list[dict[str, Any]]:
        columns = columns_of(rows)
        target = ""
        if upsert.target is not None:
            target = "(" + ", ".join(f'"{column}"' for column in upsert.target) + ")"
            if upsert.index_where:
                target += f" WHERE ({index_predicate(table, upsert.index_where)})"
            target += " "
        stored: list[dict[str, Any]] = []
        for chunk in _chunks(rows, len(columns) + 2 + len(upsert.assignments)):
            bind = Binder()
            sql = _insert_sql(table, chunk, columns=columns, tenant=tenant, bind=bind)
            if upsert.assignments:
                qualifier = f"{table.qualified}."
                sets = _set_sql(table, upsert.assignments, qualifier=qualifier, bind=bind)
                sql += f" ON CONFLICT {target}DO UPDATE SET {sets}"
                if upsert.tenant_guard and table.tenant_column is not None:
                    sql += f' WHERE {qualifier}"{table.tenant_column}" = {bind(tenant)}'
            else:
                sql += f" ON CONFLICT {target}DO NOTHING"
            stored.extend(await self._fetch(sql + " RETURNING *", bind.params))
        return stored

    @override
    async def update_rows(
        self, table: Table, tenant: UUID | None, values: Mapping[str, Any], where: Where
    ) -> list[dict[str, Any]]:
        bind = Binder()
        assignments = _set_sql(table, values, qualifier="", bind=bind)
        condition = where_sql(table, where, tenant, bind)
        sql = f"UPDATE {table.qualified} SET {assignments} WHERE {condition} RETURNING *"  # noqa: S608 identifiers from the Table, values bound
        return await self._fetch(sql, bind.params)

    @override
    async def delete_rows(
        self, table: Table, tenant: UUID | None, where: Where
    ) -> list[dict[str, Any]]:
        bind = Binder()
        condition = where_sql(table, where, tenant, bind)
        sql = f"DELETE FROM {table.qualified} WHERE {condition} RETURNING *"  # noqa: S608 identifiers from the Table, values bound
        return await self._fetch(sql, bind.params)

    @override
    async def run_raw(self, sql: str, args: Sequence[Any]) -> list[dict[str, Any]]:
        return await self._fetch(sql, args)

    @override
    async def enabled_modules(self, tenant: UUID) -> frozenset[str] | None:
        """Read on the caller's connection, so the transaction's own changes count.

        On a :class:`TenantConnection` of ``tenant`` the result is memoized
        for its transaction (:attr:`TenantConnection.enabled_modules_memo`);
        a plain connection reads it per write call.
        """
        connection = self._connection
        scoped: TenantConnection | None = (
            connection
            if isinstance(connection, TenantConnection) and connection.tenant_id == tenant
            else None
        )
        if scoped is not None and scoped.enabled_modules_memo is not None:
            return scoped.enabled_modules_memo
        rows = await connection.fetch(
            "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
            tenant,
        )
        enabled = frozenset(str(row["module"]) for row in rows)
        if scoped is not None:
            scoped.enabled_modules_memo = enabled
        return enabled

    @override
    def savepoint(self) -> AbstractAsyncContextManager[Any]:
        return _transaction(self._connection)


@asynccontextmanager
async def _transaction(connection: Any) -> AsyncIterator[Any]:
    async with connection.transaction() as transaction:
        yield transaction


def _lock(*, delete: bool) -> str:
    """The row lock of a pre-read: the one the write itself would take."""
    return "FOR UPDATE" if delete else "FOR NO KEY UPDATE"


def store_for(connection: Any) -> RowStore:
    """The store behind ``connection``: the double itself, or Postgres."""
    raw = connection.unscoped if isinstance(connection, TenantConnection) else connection
    return raw if isinstance(raw, RowStore) else SqlStore(connection)
