"""The tenant-scoped connection every engine, worker and module query uses.

Postgres no longer filters rows by tenant (issue #343): the engine does.
:class:`TenantConnection` wraps the ``erp_engine`` connection of one request
or job transaction and carries the tenant it is scoped to. Code reads
``tx.connection`` exactly as before (``fetch``, ``fetchrow``, ``fetchval``,
``execute``, ``executemany``, ``cursor``, ``transaction``, ...), and passes
the tenant id as a bound parameter of every tenant-table statement::

    await tx.connection.fetch(
        "SELECT id FROM sales.sales_order WHERE tenant_id = $1 AND status = $2",
        tx.connection.tenant_id,
        "open",
    )

With the guard on (``ERP_TENANT_SQL_GUARD=enforce``, which the test suite
sets through the ``erp_core.testing`` pytest plugin) every statement is
checked before it reaches Postgres: :func:`erp_core.data.tenant_sql.analyze`
must prove that each tenant-table reference is anchored to a ``$n``
parameter, and **every such parameter must be bound to this connection's
tenant**. A statement that fails either check raises
:class:`TenantScopeError` instead of running. The analysis is cached per SQL
text, so the guard costs a dictionary lookup on the hot path.

:attr:`TenantConnection.unscoped` hands out the raw connection for the few
kernel paths that must run statements the analysis cannot prove (DDL,
catalogue reads with dynamic names); module code never uses it (the CI guard
``tools/ci/check_tenant_sql.py`` fails on it).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from typing import Any, Literal
from uuid import UUID

from erp_core.data.tenant_sql import analyze, is_tenant_table

__all__ = [
    "GUARD_ENV",
    "TenantConnection",
    "TenantScopeError",
    "check_tenant_scope",
    "guard_mode",
]

#: Environment variable that switches the runtime guard on (``enforce``).
GUARD_ENV = "ERP_TENANT_SQL_GUARD"

type GuardMode = Literal["off", "enforce"]


class TenantScopeError(RuntimeError):
    """A statement could not be proven to touch only the scoped tenant."""


def guard_mode() -> GuardMode:
    """The current guard mode (read per call, so tests can flip it)."""
    return "enforce" if os.environ.get(GUARD_ENV, "").strip().lower() == "enforce" else "off"


def check_tenant_scope(sql: str, args: Sequence[Any], tenant_id: UUID) -> None:
    """Raise :class:`TenantScopeError` unless ``sql`` is confined to ``tenant_id``."""
    analysis = analyze(sql)
    if analysis.violations:
        raise TenantScopeError(
            "tenant-table statement without a provable tenant predicate: "
            + "; ".join(analysis.violations)
            + f"\nSQL: {_shorten(sql)}"
        )
    wanted = str(tenant_id)
    for position in sorted(analysis.tenant_params):
        if position > len(args):
            raise TenantScopeError(
                f"tenant predicate ${position} has no bound value\nSQL: {_shorten(sql)}"
            )
        value = args[position - 1]
        if value is None or str(value) != wanted:
            raise TenantScopeError(
                f"tenant predicate ${position} is bound to {value!r}, not the scoped tenant"
                f"\nSQL: {_shorten(sql)}"
            )


def _shorten(sql: str, limit: int = 400) -> str:
    flat = " ".join(sql.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


class TenantConnection:
    """An engine connection confined to one tenant (see the module docstring)."""

    __slots__ = ("_connection", "_tenant_id")

    def __init__(self, connection: Any, tenant_id: UUID) -> None:
        if isinstance(connection, TenantConnection):
            connection = connection.unscoped
        self._connection = connection
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> UUID:
        """The tenant every statement on this connection must be scoped to."""
        return self._tenant_id

    @property
    def unscoped(self) -> Any:
        """The raw connection, outside the guard (kernel use only; see module docs)."""
        return self._connection

    def _check(self, sql: str, args: Sequence[Any]) -> None:
        if guard_mode() == "enforce":
            check_tenant_scope(sql, args, self._tenant_id)

    async def fetch(self, query: str, *args: Any, **kwargs: Any) -> list[Any]:
        """Run a guarded ``fetch`` on the tenant connection."""
        self._check(query, args)
        return await self._connection.fetch(query, *args, **kwargs)  # type: ignore[no-any-return]

    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any:
        """Run a guarded ``fetchrow`` on the tenant connection."""
        self._check(query, args)
        return await self._connection.fetchrow(query, *args, **kwargs)

    async def fetchval(self, query: str, *args: Any, **kwargs: Any) -> Any:
        """Run a guarded ``fetchval`` on the tenant connection."""
        self._check(query, args)
        return await self._connection.fetchval(query, *args, **kwargs)

    async def execute(self, query: str, *args: Any, **kwargs: Any) -> str:
        """Run a guarded ``execute`` on the tenant connection."""
        self._check(query, args)
        return await self._connection.execute(query, *args, **kwargs)  # type: ignore[no-any-return]

    async def executemany(self, command: str, args: Iterable[Sequence[Any]], **kwargs: Any) -> None:
        """Run a guarded ``executemany``; every row is checked against the tenant."""
        rows = list(args)
        if guard_mode() == "enforce":
            analysis = analyze(command)
            if analysis.touches_tenant_tables or analysis.violations:
                for row in rows or [()]:
                    check_tenant_scope(command, row, self._tenant_id)
        await self._connection.executemany(command, rows, **kwargs)

    def cursor(self, query: str, *args: Any, **kwargs: Any) -> Any:
        """Open a guarded cursor on the tenant connection."""
        self._check(query, args)
        return self._connection.cursor(query, *args, **kwargs)

    async def prepare(self, query: str, **kwargs: Any) -> Any:
        """Prepare a statement, rejecting it when the analysis finds violations."""
        if guard_mode() == "enforce" and analyze(query).violations:
            check_tenant_scope(query, (), self._tenant_id)
        return await self._connection.prepare(query, **kwargs)

    async def copy_records_to_table(
        self,
        table_name: str,
        *,
        records: Iterable[Sequence[Any]],
        columns: Sequence[str] | None = None,
        schema_name: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Copy rows into a table, rejecting rows that do not belong to this tenant."""
        rows = list(records)
        key = f"{schema_name}.{table_name}" if schema_name else table_name
        if guard_mode() == "enforce" and is_tenant_table(key.lower()):
            if not columns or "tenant_id" not in columns:
                raise TenantScopeError(f"COPY into {key} must name the tenant_id column")
            position = list(columns).index("tenant_id")
            wanted = str(self._tenant_id)
            if any(str(row[position]) != wanted for row in rows):
                raise TenantScopeError(f"COPY into {key} carries a row of another tenant")
        return await self._connection.copy_records_to_table(  # type: ignore[no-any-return]
            table_name, records=rows, columns=columns, schema_name=schema_name, **kwargs
        )

    def transaction(self, **kwargs: Any) -> Any:
        """Start a transaction on the underlying connection."""
        return self._connection.transaction(**kwargs)

    def __getattr__(self, name: str) -> Any:
        # Everything else (is_closed, add_listener, get_settings, ...) is the
        # raw connection's. The COPY helpers that read or write arbitrary
        # tables are not: they would run unchecked statements.
        if name in _UNGUARDED_SQL and guard_mode() == "enforce":
            raise TenantScopeError(f"{name}() is not tenant-guarded; use the unscoped connection")
        return getattr(self._connection, name)


_UNGUARDED_SQL = frozenset({"copy_from_query", "copy_from_table", "copy_to_table"})
