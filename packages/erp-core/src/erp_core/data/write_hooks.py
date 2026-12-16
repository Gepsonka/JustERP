"""Before- and after-write hooks on tables: what replaces triggers (issue #356).

Every write to a kernel or module table goes through
:mod:`erp_core.data.writes`, and that layer fires the hooks registered here
for the written table, **inside the caller's transaction**:

- a *before* hook runs after the affected rows were read (``SELECT ... FOR
  UPDATE``) and before the statement; raising aborts the write, and the
  caller's whole transaction rolls back;
- an *after* hook runs after the statement with the stored rows
  (``RETURNING *``); raising rolls the transaction back too.

A hook is called **once per statement batch** with every affected row as a
:class:`RowChange` (``old``/``new``), never once per row, so a bulk write
stays set-based. ``old`` is ``None`` for an inserted row, ``new`` is
``None`` for a deleted one. In a before hook ``new`` is the row as it will
be written: the values to insert (a hook may change them; the layer reads
them back after the hooks ran), or the old row with the assigned values
laid over it for an update (expression values such as
:class:`erp_core.data.writes.Now` show as themselves). After hooks see the
rows exactly as stored.

A table without hooks pays nothing: no pre-read, one statement per batch.

Hooks are process-wide and keyed by the table's ``schema.table`` name;
they fire for every tenant (the event carries the tenant and the
connection). Register them when the owning module's code is imported or
set up::

    from erp_core.data import WriteEvent, after_write

    @after_write("sales.sales_order")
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
    from erp_core.data.writes import Table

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

    ``connection`` is the caller's connection (normally the transaction's
    :class:`~erp_core.data.TenantConnection`), so a hook reads and writes in
    the same transaction. ``tenant_id`` is ``None`` only for global tables.
    """

    table: str
    op: WriteOp
    when: WriteWhen
    changes: list[RowChange]
    connection: Any
    tenant_id: UUID | None = None
    raw: bool = field(default=False)


type WriteHook = Callable[[WriteEvent], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class HookRegistration:
    """A registered hook; :meth:`remove` unregisters it (tests, reloads)."""

    registry: WriteHookRegistry
    table: str
    when: WriteWhen
    hook: WriteHook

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
        self._hooks: dict[tuple[str, WriteWhen], list[WriteHook]] = {}

    def register(self, table: str | Table, hook: WriteHook, *, when: WriteWhen) -> HookRegistration:
        """Run ``hook`` before or after every write to ``table``."""
        if when not in ("before", "after"):
            raise ValueError(f"write hooks run 'before' or 'after', not {when!r}")
        name = _table_name(table)
        self._hooks.setdefault((name, when), []).append(hook)
        return HookRegistration(self, name, when, hook)

    def unregister(self, registration: HookRegistration) -> None:
        """Remove one registration (identity match)."""
        hooks = self._hooks.get((registration.table, registration.when), [])
        for index, hook in enumerate(hooks):
            if hook is registration.hook:
                del hooks[index]
                break
        if not hooks:
            self._hooks.pop((registration.table, registration.when), None)

    def hooks(self, table: str, when: WriteWhen) -> Sequence[WriteHook]:
        """The hooks for ``table`` at ``when`` (empty when none)."""
        return tuple(self._hooks.get((table, when), ()))

    def has_hooks(self, table: str) -> bool:
        """Whether any hook watches ``table`` (decides the pre-read)."""
        return (table, "before") in self._hooks or (table, "after") in self._hooks

    async def fire(self, event: WriteEvent) -> None:
        """Run the hooks for ``event.table`` at ``event.when``, in order."""
        for hook in self.hooks(event.table, event.when):
            await hook(event)


#: The process-wide registry the write layer consults.
write_hooks = WriteHookRegistry()


def before_write(table: str | Table) -> Callable[[WriteHook], WriteHook]:
    """Decorator: register a before-write hook on ``table``."""

    def decorate(hook: WriteHook) -> WriteHook:
        write_hooks.register(table, hook, when="before")
        return hook

    return decorate


def after_write(table: str | Table) -> Callable[[WriteHook], WriteHook]:
    """Decorator: register an after-write hook on ``table``."""

    def decorate(hook: WriteHook) -> WriteHook:
        write_hooks.register(table, hook, when="after")
        return hook

    return decorate
