"""In-memory double of the write layer (issue #356).

:class:`InMemoryTables` stores the rows of :class:`~erp_core.data.Table`
writes in Python, so module unit tests exercise the real write functions
(:func:`erp_core.data.insert`, :func:`~erp_core.data.update_where`, ...)
with the same column checks, tenant injection and write hooks as Postgres::

    tables = InMemoryTables()
    engine = memory_engine(tenant_id=TENANT_A, tables=tables)
    await insert(engine.tx.connection, LEDGER, {"account": "1000", "amount": 5})
    assert tables.rows(LEDGER, tenant_id=TENANT_A)[0]["amount"] == 5

It follows Postgres semantics (a parity test runs the same scenarios on
both):

- tenant scoping: rows carry the tenant column; writes and predicates
  never cross tenants;
- the table key is unique per tenant (``id`` is generated when the key is
  ``id`` and missing), and so is every ``Table(unique=...)`` constraint
  (as declared; ``NULL`` never conflicts). A violation raises
  :class:`asyncpg.UniqueViolationError`;
- column defaults from ``Table(defaults=...)``; a column without one
  reads as ``None``;
- the expressions and predicates evaluate themselves
  (:meth:`~erp_core.data.Expr.evaluate`, :meth:`~erp_core.data.Predicate.matches`)
  with SQL ``NULL`` rules;
- upserts: conflicts on the named columns (and the partial-index
  predicate), an untargeted ``DO NOTHING`` skipping any unique violation,
  and a batch updating one row twice raises
  :class:`asyncpg.CardinalityViolationError`;
- atomicity: a write call that raises (a constraint, a before or after
  hook) leaves no partial change, and ``async with tables.transaction():``
  (also ``connection.transaction()`` on a connection around the tables, or
  ``start``/``commit``/``rollback``) rolls back everything inside it;
- module hooks: ``InMemoryTables(enabled_modules={tenant: {"sales"}})``
  says which modules each tenant has enabled (a tenant missing from the
  mapping has none); without it every module counts as enabled.

What it does not model: column types (values are stored as given), CHECK
and foreign-key constraints, a conflict target that matches no unique
constraint, the transaction time (``NOW`` is the time of each evaluation),
and SQL: a raw statement (``fetch``, ``execute``,
:func:`~erp_core.data.raw_write`) raises :class:`NoDatabaseError`.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self, override
from uuid import UUID, uuid4

import asyncpg

from erp_core.data.writes import Expr, InRows, RowStore, Table, Upsert, Where, WhereKey
from erp_core.data.writes.expressions import row_matches

__all__ = ["InMemoryTables", "MemoryTransaction", "NoDatabaseError"]


class NoDatabaseError(RuntimeError):
    """A unit test on the in-memory double reached for the database."""


def _norm(value: Any) -> Any:
    return str(value) if isinstance(value, UUID) else value


def _value(value: Any, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any]) -> Any:
    if isinstance(value, Expr):
        return value.evaluate(column, current, proposed, datetime.now(UTC))
    return value


def _default(value: Any) -> Any:
    if isinstance(value, Expr):
        return value.evaluate("", {}, {}, datetime.now(UTC))
    return value() if callable(value) else value


class MemoryTransaction:
    """A transaction on :class:`InMemoryTables`: rolls its rows back on error.

    Use it as ``async with tables.transaction():`` or, like asyncpg's,
    with :meth:`start`, :meth:`commit` and :meth:`rollback`.
    """

    __slots__ = ("_snapshot", "_tables")

    def __init__(self, tables: InMemoryTables) -> None:
        self._tables = tables
        self._snapshot: dict[str, list[dict[str, Any]]] | None = None

    async def start(self) -> None:
        """Remember the rows as they are now."""
        self._snapshot = self._tables.snapshot()

    async def commit(self) -> None:
        """Keep the changes."""
        self._snapshot = None

    async def rollback(self) -> None:
        """Put the rows back as they were at :meth:`start`."""
        if self._snapshot is not None:
            self._tables.restore(self._snapshot)
        self._snapshot = None

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is None:
            await self.commit()
        else:
            await self.rollback()


class InMemoryTables(RowStore):
    """Rows per table, written through :mod:`erp_core.data.writes` (see module docs)."""

    def __init__(
        self, *, enabled_modules: Mapping[UUID | str, Iterable[str]] | None = None
    ) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {}
        self._enabled: dict[str, frozenset[str]] | None = (
            None
            if enabled_modules is None
            else {str(tenant): frozenset(modules) for tenant, modules in enabled_modules.items()}
        )

    def rows(self, table: Table | str, *, tenant_id: UUID | None = None) -> list[dict[str, Any]]:
        """A copy of the stored rows of ``table`` (of one tenant when given)."""
        name = table if isinstance(table, str) else table.name
        stored = self._tables.get(name, [])
        if tenant_id is not None and isinstance(table, Table) and table.tenant_column:
            stored = [row for row in stored if _norm(row[table.tenant_column]) == _norm(tenant_id)]
        return copy.deepcopy(stored)

    def snapshot(self) -> dict[str, list[dict[str, Any]]]:
        """A copy of every row (see :meth:`restore`)."""
        return copy.deepcopy(self._tables)

    def restore(self, snapshot: dict[str, list[dict[str, Any]]]) -> None:
        """Put every row back as :meth:`snapshot` returned it."""
        self._tables = snapshot

    def transaction(self) -> MemoryTransaction:
        """A transaction (or savepoint) that rolls the rows back if it raises."""
        return MemoryTransaction(self)

    @override
    def atomic(self) -> MemoryTransaction:
        return MemoryTransaction(self)

    @override
    def savepoint(self) -> MemoryTransaction:
        return MemoryTransaction(self)

    @override
    async def enabled_modules(self, tenant: UUID) -> frozenset[str] | None:
        if self._enabled is None:
            return None
        return self._enabled.get(str(tenant), frozenset())

    def __getattr__(self, name: str) -> Any:
        raise NoDatabaseError(
            f"the in-memory tables run no SQL (tried connection.{name});"
            " cover this path with a `db` integration test"
        )

    # -- rows and constraints ---------------------------------------------------
    def _rows(self, table: Table) -> list[dict[str, Any]]:
        return self._tables.setdefault(table.name, [])

    def _selected(self, table: Table, tenant: UUID | None, where: Where) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        selected = []
        for row in self._rows(table):
            if table.tenant_column and _norm(row.get(table.tenant_column)) != _norm(tenant):
                continue
            if row_matches(row, where, now):
                selected.append(row)
        return selected

    @staticmethod
    def _constraints(table: Table) -> list[tuple[str, ...]]:
        key = ((table.tenant_column,) if table.tenant_column else ()) + table.key
        return [key, *table.unique]

    @staticmethod
    def _same(row: Mapping[str, Any], other: Mapping[str, Any], columns: Sequence[str]) -> bool:
        values = [(row.get(column), other.get(column)) for column in columns]
        return all(a is not None and b is not None and _norm(a) == _norm(b) for a, b in values)

    def _conflict(
        self, table: Table, row: Mapping[str, Any], columns: Sequence[str], where: Where
    ) -> dict[str, Any] | None:
        now = datetime.now(UTC)
        for other in self._rows(table):
            if other is row or not self._same(row, other, columns):
                continue
            if row_matches(other, where, now):
                return other
        return None

    def _violation(self, table: Table, row: Mapping[str, Any]) -> tuple[str, ...] | None:
        for columns in self._constraints(table):
            if self._conflict(table, row, columns, {}) is not None:
                return columns
        return None

    def _check_unique(self, table: Table, row: Mapping[str, Any]) -> None:
        columns = self._violation(table, row)
        if columns is not None:
            raise asyncpg.UniqueViolationError(
                f"duplicate key value violates unique constraint on {table.name}"
                f" ({', '.join(columns)})"
            )

    def _new_row(
        self, table: Table, tenant: UUID | None, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        row: dict[str, Any] = dict.fromkeys(sorted(table.columns))
        if table.tenant_column:
            row[table.tenant_column] = tenant
        for name, default in table.defaults.items():
            if name not in values:
                row[name] = _default(default)
        for name, value in values.items():
            row[name] = _value(value, name, {}, values)
        if table.key == ("id",) and row.get("id") is None:
            row["id"] = uuid4()
        return row

    @staticmethod
    def _assign(
        row: dict[str, Any], assignments: Mapping[str, Any], proposed: Mapping[str, Any]
    ) -> None:
        before = dict(row)
        for name, value in assignments.items():
            row[name] = _value(value, name, before, proposed)

    # -- the RowStore interface ---------------------------------------------------
    @override
    async def select_locked(
        self, table: Table, tenant: UUID | None, where: Where, *, delete: bool = False
    ) -> list[dict[str, Any]]:
        del delete  # no locks in memory
        return copy.deepcopy(self._selected(table, tenant, where))

    @override
    async def select_locked_all_tenants(
        self, table: Table, where: Where, *, delete: bool = False
    ) -> list[dict[str, Any]]:
        del delete  # no locks in memory
        now = datetime.now(UTC)
        return copy.deepcopy([row for row in self._rows(table) if row_matches(row, where, now)])

    @override
    async def select_conflicting(
        self,
        table: Table,
        tenant: UUID | None,
        natural: Sequence[str],
        rows: Sequence[Mapping[str, Any]],
        conflict_where: Where,
    ) -> list[dict[str, Any]]:
        where: dict[WhereKey, Any] = {}
        where.update(conflict_where.items())
        if natural:
            pairs = [tuple(row.get(column) for column in natural) for row in rows]
            where[tuple(natural)] = InRows(pairs)
        return copy.deepcopy(self._selected(table, tenant, where))

    @override
    async def insert_rows(
        self, table: Table, tenant: UUID | None, rows: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        stored = []
        for values in rows:
            row = self._new_row(table, tenant, values)
            self._check_unique(table, row)
            self._rows(table).append(row)
            stored.append(row)
        return copy.deepcopy(stored)

    @override
    async def upsert_rows(
        self,
        table: Table,
        tenant: UUID | None,
        rows: Sequence[Mapping[str, Any]],
        upsert: Upsert,
    ) -> list[dict[str, Any]]:
        stored: list[dict[str, Any]] = []
        touched: set[int] = set()
        for values in rows:
            proposed = self._new_row(table, tenant, values)
            existing = (
                self._conflict(table, proposed, upsert.target, upsert.index_where)
                if upsert.target is not None
                else None
            )
            if existing is None:
                if upsert.target is None and self._violation(table, proposed) is not None:
                    continue  # an untargeted DO NOTHING skips any unique violation
                self._check_unique(table, proposed)
                self._rows(table).append(proposed)
                touched.add(id(proposed))
                stored.append(proposed)
            elif upsert.assignments and self._updates(table, tenant, existing, upsert):
                if id(existing) in touched:
                    raise asyncpg.CardinalityViolationError(
                        "ON CONFLICT DO UPDATE command cannot affect row a second time"
                    )
                self._assign(existing, upsert.assignments, proposed)
                self._check_unique(table, existing)
                touched.add(id(existing))
                stored.append(existing)
        return copy.deepcopy(stored)

    @staticmethod
    def _updates(
        table: Table, tenant: UUID | None, existing: Mapping[str, Any], upsert: Upsert
    ) -> bool:
        """Whether the ``DO UPDATE`` applies (its tenant ``WHERE``, when it has one)."""
        column = table.tenant_column
        if not upsert.tenant_guard or column is None:
            return True
        return bool(_norm(existing.get(column)) == _norm(tenant))

    @override
    async def update_rows(
        self, table: Table, tenant: UUID | None, values: Mapping[str, Any], where: Where
    ) -> list[dict[str, Any]]:
        stored = self._selected(table, tenant, where)
        for row in stored:
            self._assign(row, values, {})
        for row in stored:
            self._check_unique(table, row)
        return copy.deepcopy(stored)

    @override
    async def delete_rows(
        self, table: Table, tenant: UUID | None, where: Where
    ) -> list[dict[str, Any]]:
        doomed = self._selected(table, tenant, where)
        ids = {id(row) for row in doomed}
        self._tables[table.name] = [row for row in self._rows(table) if id(row) not in ids]
        return copy.deepcopy(doomed)

    @override
    async def run_raw(self, sql: str, args: Sequence[Any]) -> list[dict[str, Any]]:
        raise NoDatabaseError(
            "raw_write runs SQL; the in-memory tables cannot: cover it with a `db` test"
        )
