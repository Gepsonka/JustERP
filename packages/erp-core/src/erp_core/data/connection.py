"""The tenant-scoped connection every engine, worker and module query uses.

Postgres no longer filters rows by tenant (issue #343): the engine does.
:class:`TenantConnection` wraps the engine connection of one request
or job transaction and carries the tenant it is scoped to. Code reads
``tx.connection`` exactly as before (``fetch``, ``fetchrow``, ``fetchval``,
``execute``, ``executemany``, ``fetchmany``, ``cursor``, ``prepare``,
``transaction``, ...), and passes the tenant id as a bound parameter of every
tenant-table statement::

    await tx.connection.fetch(
        "SELECT id FROM sales.sales_order WHERE tenant_id = $1 AND status = $2",
        tx.connection.tenant_id,
        "open",
    )

Every statement is checked before it reaches Postgres:
:func:`erp_core.data.tenant_sql.analyze` must prove that each tenant-table
reference is anchored to a ``$n`` parameter, and **every such parameter must
be bound to this connection's tenant**. What happens to a statement that
fails depends on ``ERP_TENANT_SQL_GUARD``:

- ``log`` (the default): the refusal is logged as a structured warning
  (``tenant_sql_guard`` with the statement fingerprint and the reason, never
  a parameter value) and the statement runs;
- ``enforce`` (every test run, through the ``erp_core.pytest_plugin``): it
  raises :class:`TenantScopeError` instead of running;
- ``off``: no check at all (an explicit opt-out).

The analysis is cached per SQL text, so the guard costs a dictionary lookup
on the hot path.

:attr:`TenantConnection.unscoped` hands out the raw connection for the few
kernel paths that must run statements the analysis cannot prove (DDL,
catalogue reads with dynamic names); module code never uses it (the CI guard
``tools/ci/check_tenant_sql.py`` fails on it).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections.abc import Callable, Generator, Iterable, Sequence
from types import TracebackType
from typing import Any, Final, Literal, Self
from uuid import UUID
from weakref import WeakKeyDictionary

import asyncpg

from erp_core.data.components import Component, check_component_access, current_component
from erp_core.data.tenant_sql import ENTITY_COLUMNS, analyze, is_tenant_table

__all__ = [
    "DEFAULT_GUARD_MODE",
    "GUARD_ENV",
    "GuardMode",
    "TenantConnection",
    "TenantScopeError",
    "check_tenant_scope",
    "guard_mode",
    "tenant_scope_problem",
]

logger = logging.getLogger("erp_core.tenant_sql_guard")

#: Environment variable that selects the runtime guard mode.
GUARD_ENV = "ERP_TENANT_SQL_GUARD"

#: How long a call waits before it is refused on a connection that was taken away.
REFUSAL_SECONDS: Final = 1.0

type GuardMode = Literal["off", "log", "enforce"]

#: The mode outside tests (maintainer decision, issue #343): report and run.
DEFAULT_GUARD_MODE: GuardMode = "log"

_MODES: dict[str, GuardMode] = {"off": "off", "log": "log", "enforce": "enforce"}


class TenantScopeError(RuntimeError):
    """A statement could not be proven to touch only the scoped tenant.

    A developer-facing programming error, raised only in ``enforce`` mode
    (tests): it is never mapped to an API error code and surfaces as a 500,
    because it means engine or module code is missing its tenant predicate.
    """


def guard_mode() -> GuardMode:
    """The current guard mode (read per call, so tests can flip it)."""
    raw = os.environ.get(GUARD_ENV, "").strip().lower()
    return _MODES.get(raw, DEFAULT_GUARD_MODE)


def tenant_scope_problem(sql: str, args: Sequence[Any], tenant_id: UUID) -> str | None:
    """Why ``sql`` with ``args`` is not confined to ``tenant_id`` (``None`` if it is).

    The reason never contains a parameter value.
    """
    analysis = analyze(sql)
    if analysis.violations:
        return "tenant-table statement without a provable tenant predicate: " + "; ".join(
            analysis.violations
        )
    wanted = str(tenant_id)
    for position in sorted(analysis.tenant_params):
        if position > len(args):
            return f"tenant predicate ${position} has no bound value"
        value = args[position - 1]
        if value is None or str(value) != wanted:
            return f"tenant predicate ${position} is not bound to the scoped tenant"
    return None


def check_tenant_scope(sql: str, args: Sequence[Any], tenant_id: UUID) -> None:
    """Raise :class:`TenantScopeError` unless ``sql`` is confined to ``tenant_id``."""
    problem = tenant_scope_problem(sql, args, tenant_id)
    if problem is not None:
        raise TenantScopeError(f"{problem}\nSQL: {_shorten(sql)}")


def _guard(sql: str, rows: Iterable[Sequence[Any]], tenant_id: UUID) -> None:
    """Check ``sql``: the component's table access, then the tenant guard's mode.

    A tenant connection is the engine's unless the code declared another
    component (:func:`~erp_core.data.components.acting_as`). A refused table
    always raises :class:`~erp_core.data.components.ComponentAccessError`,
    whatever the tenant guard's mode, and so does a statement on the tables that
    many entities share (:data:`~erp_core.data.tenant_sql.ENTITY_COLUMNS`) unless
    the guard is off.
    """
    check_component_access(analyze(sql).tables, current_component() or Component.ENGINE)
    mode = guard_mode()
    if mode == "off":
        return
    # A record without its entity would be shown with the rights of another one.
    # No statement from before there were such tables needs patience here.
    is_shared = not ENTITY_COLUMNS.keys().isdisjoint(analyze(sql).tables)
    for args in rows:
        problem = tenant_scope_problem(sql, args, tenant_id)
        if problem is None:
            continue
        if mode == "enforce" or is_shared:
            raise TenantScopeError(f"{problem}\nSQL: {_shorten(sql)}")
        _log_refusal(sql, problem)
        return


def _log_refusal(sql: str, problem: str) -> None:
    logger.warning(
        "tenant_sql_guard: %s",
        problem,
        extra={
            "event": "tenant_sql_guard",
            "fingerprint": _fingerprint(sql),
            "reason": problem,
            "statement": _shorten(sql),
        },
    )


def _fingerprint(sql: str) -> str:
    return hashlib.sha256(" ".join(sql.split()).encode()).hexdigest()[:16]


def _shorten(sql: str, limit: int = 400) -> str:
    flat = " ".join(sql.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


class _Refusing:
    """What is left of a connection that was taken away: every call waits, then fails.

    Refusing at once would not do. Whoever keeps calling, whatever comes back,
    would never let the event loop run anything else (issue #403).
    """

    def __getattr__(self, name: str) -> Self:
        return self

    def __call__(self, *_args: Any, **_kwargs: Any) -> Self:
        return self

    async def _refuse(self) -> Any:
        await asyncio.sleep(REFUSAL_SECONDS)
        raise asyncpg.InterfaceError("the connection was taken away: the handler timed out")

    def __await__(self) -> Generator[Any, None, Any]:
        return self._refuse().__await__()

    async def __aenter__(self) -> Any:
        return await self._refuse()

    async def __aexit__(self, *args: object) -> None:
        await self._refuse()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Any:
        return await self._refuse()


class _RollbackForgetting:
    """A transaction of a :class:`TenantConnection` that drops the enablement memo on rollback.

    Delegates everything to the underlying transaction (``async with``,
    ``start``, ``commit``, ``rollback``). A rolled-back transaction or
    savepoint may have undone the enablement change the memo was read
    after (or read an enablement that is gone), so the memo is dropped
    and the next module-hooked write reads it again.
    """

    __slots__ = ("__weakref__", "_forget", "_transaction")

    def __init__(self, transaction: Any, forget: Callable[[], None]) -> None:
        self._transaction = transaction
        self._forget = forget

    async def __aenter__(self) -> Self:
        await self._transaction.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Any:
        rolled_back = exc_type is not None
        try:
            return await self._transaction.__aexit__(exc_type, exc, traceback)
        except BaseException:
            rolled_back = True  # a failed commit leaves nothing committed either
            raise
        finally:
            if rolled_back:
                self._forget()

    async def commit(self) -> None:
        try:
            await self._transaction.commit()
        except BaseException:
            self._forget()  # a failed commit (a deferred constraint) commits nothing
            raise

    async def rollback(self) -> None:
        try:
            await self._transaction.rollback()
        finally:
            self._forget()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._transaction, name)


class TenantConnection:
    """An engine connection confined to one tenant (see the module docstring).

    One wrapper per transaction is a convention, not something the class
    enforces: the enablement memo (:attr:`enabled_modules_memo`) lives on
    the wrapper object, so two wrappers of the same transaction do not
    share it. Enabling or disabling a module through one leaves the other's
    memo stale until that one calls :meth:`forget_enabled_modules`; the
    module lifecycle (:mod:`erp_core.modules.lifecycle`) does this for the
    connection it is given. Pass the one wrapper around instead of
    wrapping the same connection again.
    """

    __slots__ = ("__weakref__", "_connection", "_enabled_modules", "_holders", "_tenant_id")

    def __init__(self, connection: Any, tenant_id: UUID) -> None:
        #: Every wrapper around the raw connection or a part of it, with the
        #: attribute that holds it (:meth:`take_away`).
        self._holders: WeakKeyDictionary[Any, str] = WeakKeyDictionary()
        if isinstance(connection, TenantConnection):
            self._holders = connection._holders  # noqa: SLF001 its own class
            connection = connection.unscoped
        self._holders[self] = "_connection"
        self._connection = connection
        self._tenant_id = tenant_id
        self._enabled_modules: frozenset[str] | None = None

    @property
    def enabled_modules_memo(self) -> frozenset[str] | None:
        """The tenant's enabled modules as read in this transaction (``None``: not read yet).

        The write layer fills it the first time a module write hook watches
        a written table (:mod:`erp_core.data.write_hooks`). A
        ``TenantConnection`` lives for one transaction, so the memo does too;
        code that changes the tenant's enablement inside the transaction
        calls :meth:`forget_enabled_modules`, and a transaction or
        savepoint started through :meth:`transaction` that rolls back drops
        it (the write layer's savepoints go through it). A savepoint opened
        on the raw connection (:attr:`unscoped`) does not.
        """
        return self._enabled_modules

    @enabled_modules_memo.setter
    def enabled_modules_memo(self, modules: frozenset[str] | None) -> None:
        self._enabled_modules = modules

    def forget_enabled_modules(self) -> None:
        """Drop the enablement memo: the next module-hooked write reads it again."""
        self._enabled_modules = None

    @property
    def tenant_id(self) -> UUID:
        """The tenant every statement on this connection must be scoped to."""
        return self._tenant_id

    @property
    def unscoped(self) -> Any:
        """The raw connection, outside the guard (kernel use only; see module docs)."""
        return self._connection

    def take_away(self) -> Any:
        """Refuse all further use, after a pause each time; returns the raw connection.

        For a handler that will not stop (issue #403); the caller closes the
        connection. Statements and transactions the handler got from here are
        taken as well. Out of reach are cursors and what it got from
        :attr:`unscoped`.
        """
        raw = self._connection
        for holder, attribute in list(self._holders.items()):
            setattr(holder, attribute, _Refusing())
        return raw

    async def fetch(self, query: str, *args: Any, **kwargs: Any) -> list[Any]:
        """Run a guarded ``fetch`` on the tenant connection."""
        _guard(query, [args], self._tenant_id)
        return await self._connection.fetch(query, *args, **kwargs)  # type: ignore[no-any-return]

    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any:
        """Run a guarded ``fetchrow`` on the tenant connection."""
        _guard(query, [args], self._tenant_id)
        return await self._connection.fetchrow(query, *args, **kwargs)

    async def fetchval(self, query: str, *args: Any, **kwargs: Any) -> Any:
        """Run a guarded ``fetchval`` on the tenant connection."""
        _guard(query, [args], self._tenant_id)
        return await self._connection.fetchval(query, *args, **kwargs)

    async def execute(self, query: str, *args: Any, **kwargs: Any) -> str:
        """Run a guarded ``execute`` on the tenant connection."""
        _guard(query, [args], self._tenant_id)
        return await self._connection.execute(query, *args, **kwargs)  # type: ignore[no-any-return]

    async def executemany(self, command: str, args: Iterable[Sequence[Any]], **kwargs: Any) -> None:
        """Run a guarded ``executemany``; every row is checked against the tenant."""
        rows = list(args)
        _guard(command, rows, self._tenant_id)  # no rows: nothing runs, nothing to check
        await self._connection.executemany(command, rows, **kwargs)

    async def fetchmany(self, query: str, args: Iterable[Sequence[Any]], **kwargs: Any) -> Any:
        """Run a guarded ``fetchmany``; every argument row is checked against the tenant."""
        rows = list(args)
        _guard(query, rows, self._tenant_id)  # no rows: nothing runs, nothing to check
        return await self._connection.fetchmany(query, rows, **kwargs)

    def cursor(self, query: str, *args: Any, **kwargs: Any) -> Any:
        """Open a guarded cursor on the tenant connection."""
        _guard(query, [args], self._tenant_id)
        return self._connection.cursor(query, *args, **kwargs)

    async def prepare(self, query: str, **kwargs: Any) -> _GuardedStatement:
        """Prepare a statement whose every execution is checked against the tenant."""
        statement = await self._connection.prepare(query, **kwargs)
        guarded = _GuardedStatement(statement, query, self._tenant_id)
        self._holders[guarded] = "_statement"
        return guarded

    async def copy_records_to_table(
        self,
        table_name: str,
        *,
        records: Iterable[Sequence[Any]],
        columns: Sequence[str] | None = None,
        schema_name: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Copy rows into a table, refusing rows that do not belong to this tenant."""
        rows = list(records)
        key = f"{schema_name}.{table_name}" if schema_name else table_name
        problem = self._copy_problem(key, rows, columns)
        if problem is not None:
            if guard_mode() == "enforce":
                raise TenantScopeError(problem)
            if guard_mode() == "log":
                _log_refusal(f"COPY {key}", problem)
        return await self._connection.copy_records_to_table(  # type: ignore[no-any-return]
            table_name, records=rows, columns=columns, schema_name=schema_name, **kwargs
        )

    def _copy_problem(
        self, key: str, rows: list[Sequence[Any]], columns: Sequence[str] | None
    ) -> str | None:
        if not is_tenant_table(key.lower()):
            return None
        if not columns or "tenant_id" not in columns:
            return f"COPY into {key} must name the tenant_id column"
        position = list(columns).index("tenant_id")
        wanted = str(self._tenant_id)
        if any(str(row[position]) != wanted for row in rows):
            return f"COPY into {key} carries a row of another tenant"
        return None

    def transaction(self, **kwargs: Any) -> Any:
        """Start a transaction (a savepoint inside one) on the underlying connection.

        A rollback drops :attr:`enabled_modules_memo`.
        """
        transaction = _RollbackForgetting(
            self._connection.transaction(**kwargs), self.forget_enabled_modules
        )
        self._holders[transaction] = "_transaction"
        return transaction

    def __getattr__(self, name: str) -> Any:
        # Everything else (is_closed, add_listener, get_settings, ...) is the
        # raw connection's. The COPY helpers that read or write arbitrary
        # tables are not: they would run unchecked statements.
        if name in _UNGUARDED_SQL:
            problem = f"{name}() is not tenant-guarded; use the unscoped connection"
            if guard_mode() == "enforce":
                raise TenantScopeError(problem)
            if guard_mode() == "log":
                _log_refusal(name, problem)
        return getattr(self._connection, name)


_UNGUARDED_SQL = frozenset({"copy_from_query", "copy_from_table", "copy_to_table"})


class _GuardedStatement:
    """A prepared statement that checks its bound parameters on every run."""

    __slots__ = ("__weakref__", "_query", "_statement", "_tenant_id")

    def __init__(self, statement: Any, query: str, tenant_id: UUID) -> None:
        self._statement = statement
        self._query = query
        self._tenant_id = tenant_id

    async def fetch(self, *args: Any, **kwargs: Any) -> list[Any]:
        """Run the statement with ``args`` after the tenant check."""
        _guard(self._query, [args], self._tenant_id)
        return await self._statement.fetch(*args, **kwargs)  # type: ignore[no-any-return]

    async def fetchrow(self, *args: Any, **kwargs: Any) -> Any:
        """Run the statement with ``args`` after the tenant check."""
        _guard(self._query, [args], self._tenant_id)
        return await self._statement.fetchrow(*args, **kwargs)

    async def fetchval(self, *args: Any, **kwargs: Any) -> Any:
        """Run the statement with ``args`` after the tenant check."""
        _guard(self._query, [args], self._tenant_id)
        return await self._statement.fetchval(*args, **kwargs)

    async def executemany(self, args: Iterable[Sequence[Any]], **kwargs: Any) -> None:
        """Run the statement once per row after checking every row."""
        rows = list(args)
        _guard(self._query, rows, self._tenant_id)
        await self._statement.executemany(rows, **kwargs)

    async def fetchmany(self, args: Iterable[Sequence[Any]], **kwargs: Any) -> Any:
        """Run the statement once per row after checking every row."""
        rows = list(args)
        _guard(self._query, rows, self._tenant_id)
        return await self._statement.fetchmany(rows, **kwargs)

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        """Open a cursor after the tenant check."""
        _guard(self._query, [args], self._tenant_id)
        return self._statement.cursor(*args, **kwargs)

    async def explain(self, *args: Any, analyze: bool = False) -> Any:
        """EXPLAIN the statement; ``analyze=True`` runs it, so it is checked first."""
        if analyze:
            _guard(self._query, [args], self._tenant_id)
        return await self._statement.explain(*args, analyze=analyze)

    def __getattr__(self, name: str) -> Any:
        # Introspection (get_parameters, get_attributes, ...) runs no SQL.
        return getattr(self._statement, name)
