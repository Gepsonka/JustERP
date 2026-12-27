"""Before- and after-write hooks on tables: what replaces triggers (issue #356).

Every write to a kernel or module table goes through
:mod:`erp_core.data.writes`, and that layer fires the hooks registered here
for the written table, **inside the caller's transaction**:

- a *before* hook runs after the affected rows were read (``SELECT ... FOR
  UPDATE``) and before the statement; raising aborts the write;
- an *after* hook runs after the statement with the stored rows
  (``RETURNING *``); raising undoes the write.

A write that any hook applies to runs, statement and hooks, inside a
savepoint: a raising hook rolls back the write and everything its hooks
wrote, even when the caller catches the error and goes on with its
transaction. A write without hooks takes no savepoint.

A hook is called **once per statement batch** with every affected row as a
:class:`RowChange` (``old``/``new``), never once per row, so a bulk write
stays set-based. ``old`` is ``None`` for an inserted row, ``new`` is
``None`` for a deleted one. After hooks see the rows exactly as stored.

In a before hook:

- for an insert, ``new`` is the row to insert; a hook may change it (the
  layer reads the rows back after the hooks ran);
- for an update, ``new`` is the old row with the assigned values laid over
  it; expression values are not evaluated and show as the expression
  (``{"version": Increment(1)}``). Changing ``new`` does nothing: a hook
  changes what is written through :attr:`WriteEvent.assignments`, the
  ``SET`` of the statement, the same for every row of the batch;
- for an upsert, ``old`` is the conflicting row (``None`` when the row is
  new), ``new`` the row proposed for insertion (a hook may change it), and
  :attr:`WriteEvent.assignments` the ``DO UPDATE SET``. With
  ``tenant_in_conflict=False`` ``old`` is only looked up among the writing
  tenant's rows, so a before hook may see ``RowChange(None, proposed)`` for
  a row that is then neither inserted nor updated, because another tenant
  holds the key (the after hooks do not see that row);
- for a delete, ``new`` is ``None``.

The layer checks the assignments again after the before hooks, with the
same column and expression rules as the caller's values. Raw writes
(:func:`~erp_core.data.raw_write`, ``event.raw``) differ: see there.

A table without hooks pays nothing: no pre-read, one statement per batch.

Hooks are process-wide and keyed by the table's ``schema.table`` name. A
hook registered with its owning ``module`` runs only for tenants that have
that module enabled; kernel hooks (``module=None``) always run. Enablement
is read only when a module hook watches the written table, on the caller's
connection (so a module enabled earlier in the same transaction counts),
and memoized for the transaction on its
:class:`~erp_core.data.TenantConnection`
(:attr:`~erp_core.data.TenantConnection.enabled_modules_memo`; per write
call on a plain connection). Code that changes enablement inside a
transaction drops the memo
(:meth:`~erp_core.data.TenantConnection.forget_enabled_modules`), as
:mod:`erp_core.modules.lifecycle` does, and a savepoint taken through the
wrapper that rolls back drops it too. One wrapper per transaction is a
convention (see :class:`~erp_core.data.TenantConnection`).
For an ``all_tenants`` raw write the enablement is read once per tenant,
before the statement, and used for the before and the after phase.

Register them when the owning module's code is imported or set up::

    from erp_core.data import WriteEvent, after_write

    @after_write("sales.sales_order", module="sales")
    async def track_totals(event: WriteEvent) -> None:
        for change in event.changes:
            ...
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

if TYPE_CHECKING:
    from erp_core.data.writes import SharedEntity, Table

__all__ = [
    "HookRegistration",
    "RowChange",
    "WriteEvent",
    "WriteHook",
    "WriteHookRegistry",
    "WriteOp",
    "WriteWhen",
    "after_write",
    "before_write",
    "write_hooks",
]

type WriteOp = Literal["insert", "update", "delete", "upsert"]
type WriteWhen = Literal["before", "after"]


@dataclass(slots=True)
class RowChange:
    """One affected row: ``old`` before the write, ``new`` after it."""

    old: dict[str, Any] | None
    new: dict[str, Any] | None


@dataclass(slots=True)
class WriteEvent:
    """What a write hook receives: one statement batch on one table.

    ``connection`` is a connection in the caller's transaction, so a hook
    reads and writes in it: for a tenant table always a
    :class:`~erp_core.data.TenantConnection` scoped to ``tenant_id`` (the
    layer wraps a plain connection the caller passed with ``tenant_id=``);
    for a global table the caller's connection, and ``tenant_id`` is
    ``None``. ``entity`` says whose rows of a shared table the write is about
    (``None`` for every other table). ``assignments`` is the ``SET`` of an update or the ``DO
    UPDATE SET`` of an upsert (empty for inserts and deletes); a before hook
    may add or change entries (see the module docs).
    """

    table: str
    op: WriteOp
    when: WriteWhen
    changes: list[RowChange]
    connection: Any
    tenant_id: UUID | None = None
    entity: SharedEntity | None = None
    raw: bool = False
    assignments: dict[str, Any] = field(default_factory=dict)

    @property
    def assigned(self) -> frozenset[str]:
        """The columns the statement assigns (keys of :attr:`assignments`).

        For hooks that react to particular columns; the version bump of
        #358 is its first product use.
        """
        return frozenset(self.assignments)


type WriteHook = Callable[[WriteEvent], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class HookRegistration:
    """A registered hook; :meth:`remove` unregisters it (tests, reloads)."""

    registry: WriteHookRegistry
    table: str
    when: WriteWhen
    hook: WriteHook
    module: str | None = None

    def remove(self) -> None:
        """Unregister this hook (a no-op when it is already gone)."""
        self.registry.unregister(self)


def _table_name(table: str | Table) -> str:
    name = table if isinstance(table, str) else table.name
    schema, dot, relation = name.partition(".")
    if not dot or not schema or not relation:
        raise ValueError(f"write hooks take a 'schema.table' name, got {name!r}")
    return name


class WriteHookRegistry:
    """Hooks per ``schema.table`` and moment, in registration order."""

    def __init__(self) -> None:
        self._hooks: dict[tuple[str, WriteWhen], list[HookRegistration]] = {}

    def register(
        self,
        table: str | Table,
        hook: WriteHook,
        *,
        when: WriteWhen,
        module: str | None = None,
    ) -> HookRegistration:
        """Run ``hook`` before or after every write to ``table``.

        ``module`` names the owning module: the hook then runs only for
        tenants with that module enabled. ``None`` is the kernel (always).
        """
        if when not in ("before", "after"):
            raise ValueError(f"write hooks run 'before' or 'after', not {when!r}")
        name = _table_name(table)
        registration = HookRegistration(self, name, when, hook, module)
        self._hooks.setdefault((name, when), []).append(registration)
        return registration

    def unregister(self, registration: HookRegistration) -> None:
        """Remove one registration (identity match)."""
        key = (registration.table, registration.when)
        hooks = self._hooks.get(key, [])
        for index, known in enumerate(hooks):
            if known.hook is registration.hook and known.module == registration.module:
                del hooks[index]
                break
        if not hooks:
            self._hooks.pop(key, None)

    def registrations(self, table: str, when: WriteWhen) -> Sequence[HookRegistration]:
        """The registrations for ``table`` at ``when`` (empty when none)."""
        return tuple(self._hooks.get((table, when), ()))

    def has_hooks(self, table: str) -> bool:
        """Whether any hook watches ``table`` (decides the pre-read)."""
        return (table, "before") in self._hooks or (table, "after") in self._hooks

    def modules(self, table: str) -> frozenset[str]:
        """The modules owning hooks on ``table`` (empty: kernel hooks only)."""
        return frozenset(
            registration.module
            for key in ((table, "before"), (table, "after"))
            for registration in self._hooks.get(key, ())
            if registration.module is not None
        )

    async def fire(self, event: WriteEvent, *, enabled: frozenset[str] | None = None) -> None:
        """Run the hooks for ``event.table`` at ``event.when``, in order.

        ``enabled`` is the tenant's enabled modules: a module hook whose
        module is not in it is skipped (``None``: run every hook).
        """
        for registration in self.registrations(event.table, event.when):
            if enabled is None or registration.module is None or registration.module in enabled:
                await registration.hook(event)


#: The process-wide registry the write layer consults.
write_hooks = WriteHookRegistry()


def before_write(
    table: str | Table, *, module: str | None = None
) -> Callable[[WriteHook], WriteHook]:
    """Decorator: register a before-write hook on ``table`` (owned by ``module``)."""

    def decorate(hook: WriteHook) -> WriteHook:
        write_hooks.register(table, hook, when="before", module=module)
        return hook

    return decorate


def after_write(
    table: str | Table, *, module: str | None = None
) -> Callable[[WriteHook], WriteHook]:
    """Decorator: register an after-write hook on ``table`` (owned by ``module``)."""

    def decorate(hook: WriteHook) -> WriteHook:
        write_hooks.register(table, hook, when="after", module=module)
        return hook

    return decorate
