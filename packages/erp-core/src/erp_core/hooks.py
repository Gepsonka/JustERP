"""Lifecycle hook registry: ordered, in-transaction document hooks.

Hooks let a module react to another module's entity without touching its
controller (see ``ARCHITECTURE.md`` section 10.3). Sync hooks run **inside
the document's transaction**: raising an error rolls everything back, so a
hook must never swallow exceptions and must stay fast (target under 50 ms;
slower work belongs in an async event handler).

Events (``ARCHITECTURE.md`` section 10.3, in lifecycle order)::

    before_validate -> validate -> lock_sources -> before_insert -> [INSERT] -> after_insert
    before_transition (every workflow step, before its condition)
    before_submit -> on_submit
    before_cancel -> on_cancel
    before_update -> [UPDATE] -> after_update
    before_delete -> [DELETE] -> after_delete

``validate`` / ``on_submit`` / ``on_cancel`` are the same names the
controller uses for its methods; the ``before_*`` / ``after_*`` events only
run registered hooks. ``before_transition`` only refuses: it runs before the
row is locked, so it writes and emits nothing, and ``doc`` describes the step
(``transition``, ``from_state``, ``to_state``, ``docstatus`` afterwards), not
the document. ``lock_sources`` only locks: it takes the rows that new documents
depend on, given in ``ctx.new_rows``, and may run once for all documents that a
request creates, so ``doc`` is ``None``. :func:`HookRegistry.dispatch` runs the controller
method first (when the controller defines one for the event) and then the
registered hooks, so owner invariants hold before extensions react.

Ordering: ``priority`` first (lower runs first), then module dependency
order, then registration order. Typical startup wiring (the module loader
does not exist yet, so the dependency order and declared dependencies are
explicit inputs)::

    registry = HookRegistry()
    registry.register("sales.SalesOrder", "validate", block_large_orders,
                       module="loyalty", priority=50)
    registry.freeze(
        module_order=["sales", "loyalty"],
        dependencies={"loyalty": ["sales"]},
    )
    await registry.dispatch("sales.SalesOrder", "validate", doc, ctx,
                            controller=controller_instance)

Composition problems are startup errors raised at registration or freeze
time: an unknown event name, a hook whose module is missing from
``module_order``, a hook whose module does not depend on the entity owner's
module, or any registration after ``freeze()``.

The ``ctx`` hooks receive is a :class:`HookContext` protocol
(``tenant_id``, ``user_id``, permission-aware ``get`` / ``insert`` /
``emit``, and ``sudo()``). The protocol deliberately imports no database
code; tests use a fake implementation. Every ``sudo()`` call must be
audited: implementations record the escalation (tenant, user, reason,
timestamp) in the audit log, and fakes record it in memory so tests can
assert privileged access was explicit.

Contract notes for the real transaction context (issue #5), kept here so
both implementations agree:

- :meth:`HookRegistry.dispatch` runs the controller method **before**
  hooks, so owner invariants hold before extensions react.
- :meth:`HookContext.emit` is a **synchronous staging** call: it only
  records the event for the outbox write in the same transaction and
  never performs I/O itself.
"""

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, TypeVar, runtime_checkable
from uuid import UUID

from erp_core.errors import ValidationError

if TYPE_CHECKING:
    from erp_core.modules.features import FeaturesView
    from erp_core.services import ServiceRegistry

__all__ = [
    "HOOK_EVENTS",
    "SLOW_HOOK_MS",
    "HookContext",
    "HookDependencyError",
    "HookEvent",
    "HookRegistry",
    "HookRegistryError",
    "UnknownHookEventError",
    "dispatch_hooks",
    "freeze_hooks",
    "get_hooks",
    "global_hook_registrations",
    "hook",
    "run_hooks",
]

HookEvent = Literal[
    "before_validate",
    "validate",
    "lock_sources",
    "before_insert",
    "after_insert",
    "before_update",
    "after_update",
    "before_delete",
    "after_delete",
    "before_transition",
    "before_submit",
    "on_submit",
    "before_cancel",
    "on_cancel",
]

HOOK_EVENTS: Final[tuple[str, ...]] = (
    "before_validate",
    "validate",
    "lock_sources",
    "before_insert",
    "after_insert",
    "before_update",
    "after_update",
    "before_delete",
    "after_delete",
    "before_transition",
    "before_submit",
    "on_submit",
    "before_cancel",
    "on_cancel",
)

#: Lifecycle order of events for a create followed by submit
#: (``ARCHITECTURE.md`` section 10.3). Update, cancel and delete follow the
#: same before -> main -> after pattern for their own event pairs.
LIFECYCLE_ORDER: Final[tuple[str, ...]] = HOOK_EVENTS

#: Slow-hook warning threshold in milliseconds (``ARCHITECTURE.md`` 10.3:
#: sync hooks must stay fast, target under 50 ms).
SLOW_HOOK_MS: Final[float] = 50.0

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Awaitable[None]])


@runtime_checkable
class HookContext(Protocol):
    """Transaction-scoped context hooks receive.

    Implementations enforce field and record permissions on ``get`` /
    ``insert`` / ``emit``. :meth:`sudo` returns a privileged view of the
    same context and must record the escalation (tenant, user, reason,
    timestamp) in the audit log, so privileged access is always audited.
    ``emit`` is a synchronous staging call: it records the event for the
    outbox write in the same transaction and never performs I/O itself.
    """

    tenant_id: UUID
    user_id: UUID | None

    @property
    def provided_fields(self) -> frozenset[str]:
        """Fields a new document already has a value for.

        What the client sent on a create, or what an amendment copied,
        tables with rows included. A default may only fill the others.
        """
        ...

    @property
    def emptied_fields(self) -> frozenset[str]:
        """Fields this create or update empties: the client sent ``null``.

        ``doc`` cannot tell: a field that was empty before and is not sent
        looks the same there. 0, off or no text stands in ``doc`` for an
        emptied field whose column always holds a value. Always empty on
        other events.
        """
        ...

    @property
    def sent_fields(self) -> frozenset[str]:
        """The document's own fields that this create or update names, emptied ones too.

        A form sends back what it shows, so a field that is not here is one
        the caller was not asked about. Always empty on other events.
        """
        ...

    @property
    def amended_from(self) -> Mapping[str, Any] | None:
        """On an amendment, the header of the cancelled original; else ``None``."""
        ...

    @property
    def new_rows(self) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        """On a create, the rows the new document gets, by table field.

        ``lock_sources`` locks what they refer to, in one fixed order such as
        by id: the document takes its number after it. When a request creates
        several documents, it first runs with the rows of all of them. They
        are read-only copies. Empty otherwise; an amendment copies its rows
        after the insert.
        """
        ...

    @property
    def features(self) -> FeaturesView:
        """The tenant's feature view (``ARCHITECTURE.md`` section 9.12)."""
        ...

    @property
    def services(self) -> ServiceRegistry:
        """The process-wide services; ``optional(name)`` never raises."""
        ...

    async def get(self, entity: str, document_id: Any) -> Any:
        """Load one document the user is allowed to see."""
        ...

    async def settings(self, entity: str) -> Any:
        """Load the tenant's frozen settings snapshot for ``entity``.

        ``entity`` must be a singleton entity key. The snapshot is a
        frozen Pydantic model derived from the compiled fields (issue #37),
        with compiled defaults filled in. Reading settings never creates
        the row and never bypasses field or record permissions.
        Implementations raise a clear error for unknown or
        non-singleton entity keys.
        """
        ...

    async def insert(self, entity: str, values: Mapping[str, Any]) -> Any:
        """Insert a document through the engine (hooks and audit run)."""
        ...

    def emit(self, event_type: str, payload: Mapping[str, Any] | None = None) -> None:
        """Stage a custom event (``ARCHITECTURE.md`` section 13.2)."""
        ...

    def sudo(self, *, reason: str) -> HookContext:
        """Return a privileged view; the escalation itself is audited.

        ``reason`` is required and keyword-only so callers can never skip
        the audit trail by accident. Implementations must reject a blank
        reason (raise ``ValueError``) instead of recording an empty entry.
        """
        ...


class HookRegistryError(Exception):
    """Base error for hook composition failures (raised at startup)."""


class UnknownHookEventError(HookRegistryError):
    """A hook names an event outside ``ARCHITECTURE.md`` section 10.3."""


class HookDependencyError(HookRegistryError):
    """A hook comes from a module that does not depend on the owner's module."""


@dataclass(frozen=True, slots=True)
class _HookRegistration:
    entity: str
    event: HookEvent
    fn: Callable[..., Awaitable[None]]
    module: str | None
    priority: int
    sequence: int


def _owner_module_from_entity(entity: str) -> str:
    module, sep, _ = entity.partition(".")
    if not sep or not module:
        raise HookRegistryError(
            f"Invalid entity key {entity!r}: expected '<module>.<Entity>' "
            "(e.g. 'sales.SalesOrder') so the owning module can be recorded."
        )
    return module


def _check_module_order(module_order: Sequence[str]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for module in module_order:
        if module in seen:
            duplicates.add(module)
        seen.add(module)
    if duplicates:
        raise HookRegistryError(
            f"module_order contains duplicates: {sorted(duplicates)}. "
            "Pass each module name once, dependencies first."
        )


def _transitive_dependencies(module: str, dependencies: Mapping[str, Sequence[str]]) -> set[str]:
    """All modules ``module`` depends on, directly or transitively."""
    seen: set[str] = set()
    stack = list(dependencies.get(module, ()))
    while stack:
        dependency = stack.pop()
        if dependency in seen:
            continue
        seen.add(dependency)
        stack.extend(dependencies.get(dependency, ()))
    return seen


def _hook_name(fn: Callable[..., Any]) -> str:
    return getattr(fn, "__qualname__", repr(fn))


def _validation_from_value_error(exc: ValueError) -> ValidationError:
    """Treat a bare ``ValueError`` from a hook as a validation failure (#192).

    Hooks should raise :class:`DomainError` (usually ``ValidationError``),
    but a bare ``ValueError`` (a bad literal, a missed conversion) maps to
    the same 400 ``validation_error`` shape instead of escaping as a 500.
    Only ``ValueError`` is mapped: ``TypeError`` / ``KeyError`` and anything
    else still propagate unchanged.
    """
    return ValidationError(str(exc))


class HookRegistry:
    """Explicit registry of lifecycle hooks for one process.

    Registries are independent: create a fresh ``HookRegistry()`` in tests
    instead of sharing global state. The module-level :func:`hook`
    decorator registers into a default registry used by :func:`get_hooks`,
    :func:`freeze_hooks`, :func:`dispatch_hooks` and :func:`run_hooks`.
    """

    def __init__(self, *, slow_threshold_ms: float = SLOW_HOOK_MS) -> None:
        self._hooks: dict[tuple[str, HookEvent], list[_HookRegistration]] = {}
        self._sequence = 0
        self._slow_threshold_ms = slow_threshold_ms
        self._module_order: list[str] | None = None
        self._frozen = False

    @property
    def entities(self) -> list[str]:
        """Entity keys with at least one hook, sorted."""
        return sorted({entity for entity, _ in self._hooks})

    def register(
        self,
        entity: str,
        event: HookEvent,
        fn: F,
        *,
        module: str | None = None,
        priority: int = 100,
    ) -> F:
        """Record ``fn`` as a hook for ``entity``/``event``.

        Unknown event names fail fast so a typo can never silently never
        fire. Ordering is fixed at :meth:`freeze` (or at lookup for
        unfrozen registries): ``priority`` first, then module dependency
        order, then registration order.
        """
        self._ensure_mutable()
        self._require_known_event(event)
        _owner_module_from_entity(entity)
        self._hooks.setdefault((entity, event), []).append(
            _HookRegistration(entity, event, fn, module, priority, self._sequence)
        )
        self._sequence += 1
        return fn

    def hooks_for(self, entity: str, event: HookEvent) -> list[Callable[..., Awaitable[None]]]:
        """Hooks for ``entity``/``event`` in run order."""
        self._require_known_event(event)
        registrations = list(self._hooks.get((entity, event), []))
        if self._module_order is None:
            registrations.sort(key=lambda item: (item.priority, item.sequence))
        else:
            position = {module: index for index, module in enumerate(self._module_order)}
            registrations.sort(
                key=lambda item: (
                    item.priority,
                    position.get(item.module, len(position)) if item.module else len(position),
                    item.sequence,
                )
            )
        return [item.fn for item in registrations]

    def all_functions(self) -> list[Callable[..., Awaitable[None]]]:
        """Every registered hook function (for orphan comparison at startup)."""
        return [item.fn for registrations in self._hooks.values() for item in registrations]

    def freeze(
        self,
        *,
        module_order: Sequence[str],
        dependencies: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[tuple[str, HookEvent], list[Callable[..., Awaitable[None]]]]:
        """Validate every registration and lock the registry.

        Returns a mapping of ``(entity, event)`` to ordered hook lists.
        After ``freeze`` no more hooks can be registered; use
        :meth:`hooks_for` and :meth:`dispatch` afterwards.
        """
        order = list(module_order)
        _check_module_order(order)
        for registrations in self._hooks.values():
            for item in registrations:
                self._require_known_event(item.event)
                if item.module is not None and item.module not in order:
                    raise HookRegistryError(
                        f"Cannot order hook '{_hook_name(item.fn)}' for "
                        f"'{item.entity}' event '{item.event}': module "
                        f"'{item.module}' is not in module_order {order}. "
                        "Pass the full module dependency order to freeze()."
                    )
        if dependencies is not None:
            self._check_dependencies(order, dependencies)
        self._module_order = order
        self._frozen = True
        return {(entity, event): self.hooks_for(entity, event) for entity, event in self._hooks}

    async def dispatch(
        self,
        entity: str,
        event: HookEvent,
        doc: Any,
        ctx: HookContext,
        *,
        controller: Any | None = None,
        slow_threshold_ms: float | None = None,
    ) -> None:
        """Run the controller method and hooks for one ``entity``/``event``.

        The controller method (``validate`` / ``on_submit`` / ``on_cancel``,
        when the controller defines one for ``event``) runs first so owner
        invariants hold before extensions react; hooks then run in
        priority / module-dependency order. Each hook is timed and a
        warning is logged above ``slow_threshold_ms``. A bare
        ``ValueError`` from the controller method or a hook maps to
        ``ValidationError`` (400); every other exception propagates
        unchanged so the engine rolls the document transaction back.
        """
        self._require_known_event(event)
        threshold = self._slow_threshold_ms if slow_threshold_ms is None else slow_threshold_ms
        if controller is not None:
            method = getattr(controller, event, None)
            if callable(method):
                try:
                    outcome = method()
                    if inspect.isawaitable(outcome):
                        await outcome
                except ValueError as exc:
                    raise _validation_from_value_error(exc) from exc
        for fn in self.hooks_for(entity, event):
            await self._call_hook(entity, event, fn, doc, ctx, threshold)

    async def run(
        self,
        entity: str,
        event: HookEvent,
        *args: Any,
        slow_threshold_ms: float | None = None,
        **kwargs: Any,
    ) -> None:
        """Run hooks for ``entity``/``event`` with pass-through arguments.

        Kept for callers that forward ``(doc, ctx)`` positionally; prefer
        :meth:`dispatch`, which also runs the controller method.
        """
        self._require_known_event(event)
        threshold = self._slow_threshold_ms if slow_threshold_ms is None else slow_threshold_ms
        for fn in self.hooks_for(entity, event):
            start = time.perf_counter()
            try:
                try:
                    await fn(*args, **kwargs)
                except ValueError as exc:
                    raise _validation_from_value_error(exc) from exc
            finally:
                self._warn_if_slow(entity, event, fn, threshold, start)

    def _check_dependencies(
        self, order: list[str], dependencies: Mapping[str, Sequence[str]]
    ) -> None:
        for registrations in self._hooks.values():
            for item in registrations:
                if item.module is None:
                    continue
                owner_module = _owner_module_from_entity(item.entity)
                if item.module == owner_module:
                    continue
                declared = _transitive_dependencies(item.module, dependencies)
                if owner_module not in declared:
                    raise HookDependencyError(
                        f"Hook '{_hook_name(item.fn)}' (module '{item.module}') targets "
                        f"entity '{item.entity}' owned by module '{owner_module}', but "
                        f"'{item.module}' does not declare a dependency on "
                        f"'{owner_module}'. Add '{owner_module}' to the 'depends' list "
                        f"in modules/{item.module}/module.yaml "
                        f"(declared dependencies of '{item.module}': {sorted(declared) or 'none'})."
                    )

    def _ensure_mutable(self) -> None:
        if self._frozen:
            raise HookRegistryError("HookRegistry is frozen: register hooks before freeze().")

    @staticmethod
    def _require_known_event(event: str) -> None:
        if event not in HOOK_EVENTS:
            raise UnknownHookEventError(
                f"Unknown hook event {event!r}: expected one of {list(HOOK_EVENTS)} "
                "(ARCHITECTURE.md section 10.3). A misspelled event would silently "
                "never fire, so registration is rejected."
            )

    @staticmethod
    async def _call_hook(
        entity: str,
        event: str,
        fn: Callable[..., Awaitable[None]],
        doc: Any,
        ctx: HookContext,
        threshold_ms: float,
    ) -> None:
        start = time.perf_counter()
        try:
            try:
                outcome = fn(doc, ctx)
                if inspect.isawaitable(outcome):
                    await outcome
            except ValueError as exc:
                raise _validation_from_value_error(exc) from exc
        finally:
            HookRegistry._warn_if_slow(entity, event, fn, threshold_ms, start)

    @staticmethod
    def _warn_if_slow(
        entity: str,
        event: str,
        fn: Callable[..., Any],
        threshold_ms: float,
        start: float,
    ) -> None:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if elapsed_ms > threshold_ms:
            logger.warning(
                "Slow hook %s event '%s' %s took %.1f ms (> %.1f ms); "
                "move slow work to an async handler.",
                entity,
                event,
                _hook_name(fn),
                elapsed_ms,
                threshold_ms,
            )


_default_registry = HookRegistry()


def hook(
    entity: str, event: HookEvent, priority: int = 100, *, module: str | None = None
) -> Callable[[F], F]:
    """Mark ``fn(doc, ctx)`` as a hook for ``entity``/``event`` (global registry)."""

    def deco(fn: F) -> F:
        _default_registry.register(entity, event, fn, module=module, priority=priority)
        return fn

    return deco


def get_hooks(entity: str, event: HookEvent) -> list[Callable[..., Awaitable[None]]]:
    """Hooks for ``entity``/``event`` in run order (global registry)."""
    return _default_registry.hooks_for(entity, event)


def freeze_hooks(
    *,
    module_order: Sequence[str],
    dependencies: Mapping[str, Sequence[str]] | None = None,
) -> dict[tuple[str, HookEvent], list[Callable[..., Awaitable[None]]]]:
    """Validate and lock the global hook registry (startup)."""
    return _default_registry.freeze(module_order=module_order, dependencies=dependencies)


async def dispatch_hooks(
    entity: str,
    event: HookEvent,
    doc: Any,
    ctx: HookContext,
    *,
    controller: Any | None = None,
    slow_threshold_ms: float | None = None,
) -> None:
    """Run the controller method and hooks for one event (global registry)."""
    await _default_registry.dispatch(
        entity,
        event,
        doc,
        ctx,
        controller=controller,
        slow_threshold_ms=slow_threshold_ms,
    )


def global_hook_registrations() -> list[
    tuple[str, HookEvent, Callable[..., Awaitable[None]], str | None]
]:
    """Snapshot the global ``@hook`` decorator registry (orphan check at startup).

    Each entry is ``(entity, event, fn, module)``. Production modules reach
    the engine through ``ctx.hooks.register`` inside ``Module.register``;
    anything here that never reached the frozen engine registries is
    reported by the startup orphan check (warning, or an error under the
    strict switch).
    """
    return [
        (item.entity, item.event, item.fn, item.module)
        for registrations in _default_registry._hooks.values()
        for item in registrations
    ]


async def run_hooks(entity: str, event: HookEvent, *args: Any, **kwargs: Any) -> None:
    """Run global hooks for ``entity``/``event`` with pass-through arguments."""
    await _default_registry.run(entity, event, *args, **kwargs)
