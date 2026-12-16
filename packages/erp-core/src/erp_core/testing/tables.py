"""In-memory double of the write layer (issue #356).

:class:`InMemoryTables` stores the rows of :class:`~erp_core.data.Table`
writes in Python, so module unit tests exercise the real write functions
(:func:`erp_core.data.insert`, :func:`~erp_core.data.update_where`, ...)
with the same column checks, tenant injection and write hooks as Postgres::

    tables = InMemoryTables()
    engine = memory_engine(tenant_id=TENANT_A, tables=tables)
    await insert(engine.tx.connection, LEDGER, {"account": "1000", "amount": 5})
    assert tables.rows(LEDGER, tenant_id=TENANT_A)[0]["amount"] == 5

What it models: tenant scoping (rows carry the tenant column, writes and
predicates never cross tenants), the table key (``id`` is generated when
the key is ``id`` and missing; a duplicate key raises
:class:`asyncpg.UniqueViolationError` like Postgres), upsert conflicts on
the named columns, the value expressions (``NOW``, :class:`Increment`,
:class:`JsonbMerge`, :class:`Excluded`, :class:`AddExcluded`, ...), the
predicates, and the before/after hooks with their batches.

What it does not model: column types and defaults (a column the write
omits reads as ``None``), constraints other than the key and the upsert
conflict, and SQL: a raw statement (``fetch``, ``execute``,
:func:`~erp_core.data.raw_write`) raises :class:`NoDatabaseError`.
"""

from __future__ import annotations

import copy
import json
import operator
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, override
from uuid import UUID, uuid4

import asyncpg

from erp_core.data.writes import (
    AddExcluded,
    Append,
    Cast,
    Column,
    Default,
    Excluded,
    Expr,
    Ge,
    Gt,
    In,
    Increment,
    JsonbMerge,
    Le,
    Like,
    Lt,
    Ne,
    NotIn,
    Now,
    NowPlus,
    RowStore,
    Table,
    Where,
    _Predicate,
)

__all__ = ["InMemoryTables", "NoDatabaseError"]


class NoDatabaseError(RuntimeError):
    """A unit test on the in-memory double reached for the database."""


def _norm(value: Any) -> Any:
    return str(value) if isinstance(value, UUID) else value


_COMPARISONS: dict[type, Callable[[Any, Any], bool]] = {
    Lt: operator.lt,
    Le: operator.le,
    Gt: operator.gt,
    Ge: operator.ge,
}


def _like(current: Any, pattern: str) -> bool:
    regex = "".join(
        ".*" if char == "%" else "." if char == "_" else re.escape(char) for char in pattern
    )
    return isinstance(current, str) and re.fullmatch(regex, current, re.DOTALL) is not None


def _matches(row: Mapping[str, Any], name: str, wanted: Any) -> bool:
    current = row.get(name)
    if isinstance(wanted, _Predicate) and isinstance(wanted.value, Column):
        wanted = type(wanted)(row.get(wanted.value.name))
    if wanted is None:
        return current is None
    if isinstance(wanted, In):
        return bool(_norm(current) in {_norm(item) for item in wanted.value})
    if isinstance(wanted, Like | NotIn):
        return (
            _like(current, wanted.value)
            if isinstance(wanted, Like)
            else _norm(current) not in {_norm(item) for item in wanted.value}
        )
    if isinstance(wanted, Ne):
        return (
            current is not None
            if wanted.value is None
            else bool(_norm(current) != _norm(wanted.value))
        )
    compare = _COMPARISONS.get(type(wanted))
    if compare is not None:
        return current is not None and bool(compare(current, wanted.value))
    return bool(_norm(current) == _norm(wanted))


def _merged_json(current: Any, patch: Any) -> str:
    base = json.loads(current) if isinstance(current, str) else dict(current or {})
    return json.dumps({**base, **json.loads(patch)})


type _Current = Mapping[str, Any]

#: How each value expression evaluates: (expression, current row, column, proposed row).
_EXPRESSIONS: dict[type, Callable[[Any, _Current, str, _Current], Any]] = {
    Now: lambda _e, _c, _n, _p: datetime.now(UTC),
    Cast: lambda e, _c, _n, _p: e.value,
    Increment: lambda e, c, n, _p: (c.get(n) or 0) + e.by,
    JsonbMerge: lambda e, c, n, _p: _merged_json(c.get(n), e.value),
    Excluded: lambda _e, _c, n, p: p.get(n),
    AddExcluded: lambda _e, c, n, p: (c.get(n) or 0) + (p.get(n) or 0),
    Column: lambda e, c, _n, _p: c.get(e.name),
    Append: lambda e, c, n, _p: (c.get(n) or "") + e.text,
    NowPlus: lambda e, _c, _n, _p: datetime.now(UTC) + e.delta,
}


def _evaluate(value: Any, current: _Current, column: str, proposed: _Current) -> Any:
    if not isinstance(value, Expr):
        return value
    evaluate = _EXPRESSIONS.get(type(value))
    if evaluate is None:
        raise NotImplementedError(f"the in-memory tables cannot evaluate {value!r}")
    return evaluate(value, current, column, proposed)


class InMemoryTables(RowStore):
    """Rows per table, written through :mod:`erp_core.data.writes` (see module docs)."""

    def __init__(self) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {}

    def rows(self, table: Table | str, *, tenant_id: UUID | None = None) -> list[dict[str, Any]]:
        """A copy of the stored rows of ``table`` (of one tenant when given)."""
        name = table if isinstance(table, str) else table.name
        stored = self._tables.get(name, [])
        if tenant_id is not None and isinstance(table, Table) and table.tenant_column:
            stored = [row for row in stored if _norm(row[table.tenant_column]) == _norm(tenant_id)]
        return copy.deepcopy(stored)

    def __getattr__(self, name: str) -> Any:
        raise NoDatabaseError(
            f"the in-memory tables run no SQL (tried connection.{name});"
            " cover this path with a `db` integration test"
        )

    def _rows(self, table: Table) -> list[dict[str, Any]]:
        return self._tables.setdefault(table.name, [])

    def _selected(self, table: Table, tenant: UUID | None, where: Where) -> list[dict[str, Any]]:
        selected = []
        for row in self._rows(table):
            if table.tenant_column and _norm(row.get(table.tenant_column)) != _norm(tenant):
                continue
            if all(_matches(row, name, wanted) for name, wanted in where.items()):
                selected.append(row)
        return selected

    def _find(
        self,
        table: Table,
        tenant: UUID | None,
        keys: Sequence[str],
        row: Mapping[str, Any],
        extra: Where | None = None,
    ) -> dict[str, Any] | None:
        natural = [key for key in keys if key != table.tenant_column]
        wanted = {key: row.get(key) for key in natural} | dict(extra or {})
        found = self._selected(table, tenant, wanted)
        return found[0] if found else None

    def _new_row(
        self, table: Table, tenant: UUID | None, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        row: dict[str, Any] = dict.fromkeys(sorted(table.columns))
        if table.tenant_column:
            row[table.tenant_column] = tenant
        for name, value in values.items():
            if not isinstance(value, Default):
                row[name] = _evaluate(value, {}, name, values)
        if table.key == ("id",) and row.get("id") is None:
            row["id"] = uuid4()
        if self._find(table, tenant, table.key, row) is not None:
            raise asyncpg.UniqueViolationError(f"duplicate key in {table.name}")
        self._rows(table).append(row)
        return row

    @override
    async def select_locked(
        self, table: Table, tenant: UUID | None, where: Where
    ) -> list[dict[str, Any]]:
        return copy.deepcopy(self._selected(table, tenant, where))

    @override
    async def select_conflicting(
        self,
        table: Table,
        tenant: UUID | None,
        natural: Sequence[str],
        rows: Sequence[Mapping[str, Any]],
        conflict_where: Where,
    ) -> list[dict[str, Any]]:
        found = [self._find(table, tenant, natural, row, conflict_where) for row in rows]
        return copy.deepcopy([row for row in found if row is not None])

    @override
    async def insert_rows(
        self, table: Table, tenant: UUID | None, rows: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        return copy.deepcopy([self._new_row(table, tenant, row) for row in rows])

    @override
    async def upsert_rows(
        self,
        table: Table,
        tenant: UUID | None,
        rows: Sequence[Mapping[str, Any]],
        *,
        keys: Sequence[str],
        assignments: Mapping[str, Any],
        conflict_where: Where,
    ) -> list[dict[str, Any]]:
        stored = []
        for values in rows:
            existing = self._find(table, tenant, keys, values, conflict_where)
            if existing is None:
                stored.append(self._new_row(table, tenant, values))
            elif assignments:
                before = dict(existing)
                for name, value in assignments.items():
                    existing[name] = _evaluate(value, before, name, values)
                stored.append(existing)
        return copy.deepcopy(stored)

    @override
    async def update_rows(
        self, table: Table, tenant: UUID | None, values: Mapping[str, Any], where: Where
    ) -> list[dict[str, Any]]:
        stored = []
        for row in self._selected(table, tenant, where):
            before = dict(row)
            for name, value in values.items():
                row[name] = _evaluate(value, before, name, values)
            stored.append(row)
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
