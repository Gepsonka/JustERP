"""Async event handlers: ``@on_event`` (``ARCHITECTURE.md`` §10.5).

Handlers run **after commit, in the worker**, with retries — for emails,
webhooks, and recalculations. The request path only writes the outbox row;
the dispatcher moves it to a queue; the runner calls every handler registered
for the event type::

    from erp_core.events import on_event

    @on_event("sales.SalesOrder.submitted", retries=5, backoff="exponential")
    async def notify_warehouse(event, ctx):
        order = await ctx.get("sales.SalesOrder", event.document_id)
        await ctx.notify(role="Stock User", template="new_order_to_pick", doc=order)

Delivery is at-least-once: every event carries a unique ``event_id`` and
handlers **must be idempotent**. The runner records ``(tenant, handler,
event_id)`` in ``events.handler_deliveries`` in the same transaction as
the handler's side effects, so a redelivery never repeats them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, TypeVar, cast
from uuid import UUID

from erp_core.jobs import BackoffKind

__all__ = [
    "EventHandlerRegistry",
    "EventHandlerRegistryError",
    "EventHandlerSpec",
    "TryLaterError",
    "UnknownEventHandlerError",
    "WorkerEvent",
    "discover_event_handlers",
    "freeze_event_handlers",
    "get_event_handler_registry",
    "get_event_handlers",
    "on_event",
    "register_event_handler",
]

F = TypeVar("F", bound=Callable[..., Awaitable[object]])

#: Attribute stamped onto ``@on_event`` functions for module discovery.
HANDLER_SPEC_ATTRIBUTE: Final[str] = "__event_handler_spec__"


class TryLaterError(Exception):
    """Raised by a handler or job that cannot start its work yet.

    What it did is rolled back, and it runs again after ``seconds``. That is no
    failed attempt, so it may go on for ever: the handler must know when to give
    up. For something that is in the way for a while, such as a lock.
    """

    def __init__(self, seconds: float) -> None:
        super().__init__(f"asked to run again in {seconds:g} s")
        self.seconds = seconds


@dataclass(frozen=True, slots=True)
class WorkerEvent:
    """One event as a handler gets it.

    The payload comes from ``events.outbox`` when the handler starts; the queue
    carries none. After an anonymization of the record it is gone: ``emptied`` is
    set and ``payload`` is empty. ``event_type`` and ``document_id`` stay.
    """

    event_id: UUID
    tenant_id: UUID
    event_type: str
    entity_key: str | None
    document_id: UUID | None
    payload: Mapping[str, Any]
    attempts: int = 0
    #: The names of the records whose values are, or were, in the payload.
    records: tuple[str, ...] = ()
    emptied: bool = False


@dataclass(frozen=True, slots=True)
class EventHandlerSpec:
    """What ``@on_event`` stamps onto the function."""

    event_type: str
    timeout_seconds: float = 300.0
    max_attempts: int = 6
    base_delay_seconds: float = 5.0
    max_delay_seconds: float = 3600.0
    backoff: BackoffKind = "exponential"
    priority: int = 100

    def __str__(self) -> str:
        return self.event_type


class EventHandlerRegistryError(Exception):
    """A handler cannot be registered (frozen, unknown module)."""


class UnknownEventHandlerError(EventHandlerRegistryError):
    """Freeze referenced a module that never registered (ordering error)."""


@dataclass(frozen=True, slots=True)
class _HandlerEntry:
    spec: EventHandlerSpec
    fn: Callable[..., Awaitable[object]]
    module: str | None
    sequence: int


def on_event(
    event_type: str,
    *,
    retries: int = 5,
    backoff: BackoffKind = "exponential",
    timeout: float = 300.0,
    priority: int = 100,
    registry: EventHandlerRegistry | None = None,
) -> Callable[[F], F]:
    """Declare an async handler for ``event_type`` (``ARCHITECTURE.md`` §10.5).

    The worker runs the handler as ``await fn(event, ctx)`` inside the
    event's tenant context, retrying ``retries`` times with ``backoff``
    delays. Keep handlers idempotent: redelivery reuses the same
    ``event_id``.
    """

    def decorate(target: F) -> F:
        if not event_type or not event_type.strip():
            raise ValueError("event_type must not be blank")
        if retries < 0:
            raise ValueError(f"retries must be >= 0, got {retries}")
        if timeout <= 0:
            raise ValueError(f"timeout must be positive, got {timeout}")
        if backoff not in ("exponential", "linear", "constant"):
            raise ValueError(f"unknown backoff {backoff!r}")
        spec = EventHandlerSpec(
            event_type=event_type,
            timeout_seconds=timeout,
            max_attempts=retries + 1,
            backoff=backoff,
            priority=priority,
        )
        setattr(target, HANDLER_SPEC_ATTRIBUTE, spec)
        (registry if registry is not None else _default_handlers).register(spec, target)
        return target

    return decorate


class EventHandlerRegistry:
    """Event type -> handlers, mirroring :class:`HookRegistry` ordering.

    Ordering is ``priority`` first, then module dependency order, then
    registration order. :meth:`freeze` locks the registry; handlers for an
    event type run in :meth:`handlers_for` order inside one transaction.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, list[_HandlerEntry]] = {}
        self._sequence = 0
        self._module_order: list[str] | None = None
        self._frozen = False

    @property
    def event_types(self) -> list[str]:
        """Event types with at least one handler, sorted."""
        return sorted(self._handlers)

    def register(
        self,
        spec: EventHandlerSpec,
        fn: Callable[..., Awaitable[object]],
        *,
        module: str | None = None,
    ) -> Callable[..., Awaitable[object]]:
        """Record ``fn`` for ``spec.event_type``; frozen registries raise."""
        if self._frozen:
            raise EventHandlerRegistryError(
                "EventHandlerRegistry is frozen: register handlers before freeze()."
            )
        entry = _HandlerEntry(spec, fn, module, self._sequence)
        self._sequence += 1
        self._handlers.setdefault(spec.event_type, []).append(entry)
        return fn

    def handlers_for(
        self, event_type: str
    ) -> list[tuple[EventHandlerSpec, Callable[..., Awaitable[object]]]]:
        """Handlers for ``event_type`` in run order.

        Handlers registered for the catch-all ``"*"`` event type (for
        example the webhook fan-out, issue #55) run after the exact
        matches, ordered by the same priority/module/sequence keys.
        """
        entries = list(self._handlers.get(event_type, []))
        catch_all: list[_HandlerEntry] = []
        if event_type != "*":
            catch_all = list(self._handlers.get("*", []))
        if self._module_order is None:
            entries.sort(key=lambda item: (item.spec.priority, item.sequence))
            catch_all.sort(key=lambda item: (item.spec.priority, item.sequence))
        else:
            position = {module: index for index, module in enumerate(self._module_order)}
            entries.sort(
                key=lambda item: (
                    item.spec.priority,
                    position.get(item.module, len(position)) if item.module else len(position),
                    item.sequence,
                )
            )
            catch_all.sort(
                key=lambda item: (
                    item.spec.priority,
                    position.get(item.module, len(position)) if item.module else len(position),
                    item.sequence,
                )
            )
        entries.extend(catch_all)
        return [(entry.spec, entry.fn) for entry in entries]

    def freeze(
        self,
        *,
        module_order: Sequence[str],
        dependencies: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, list[Callable[..., Awaitable[object]]]]:
        """Validate module attribution and lock the registry.

        Every handler registered with a module must name a module in
        ``module_order``. Dependency *direction* is not checked: unlike
        hooks, events have no owning module to depend on.
        """
        order = list(module_order)
        if len(set(order)) != len(order):
            raise UnknownEventHandlerError(f"duplicate module in module_order {order}")
        for entries in self._handlers.values():
            for item in entries:
                if item.module is not None and item.module not in order:
                    raise UnknownEventHandlerError(
                        f"handler '{_handler_name(item.fn)}' for '{item.spec.event_type}': "
                        f"module {item.module!r} is not in module_order {order}."
                    )
        if dependencies is not None:
            for module, deps in dependencies.items():
                for dep in deps:
                    if dep not in order:
                        raise UnknownEventHandlerError(
                            f"dependency {dep!r} of module {module!r} "
                            f"is not in module_order {order}."
                        )
        self._module_order = order
        self._frozen = True
        return {
            event_type: [fn for _, fn in self.handlers_for(event_type)]
            for event_type in self._handlers
        }


def _handler_name(fn: Callable[..., object]) -> str:
    return getattr(fn, "__qualname__", repr(fn))


_default_handlers = EventHandlerRegistry()


def get_event_handler_registry() -> EventHandlerRegistry:
    """The process-wide handler registry populated by ``@on_event``."""
    return _default_handlers


def get_event_handlers() -> EventHandlerRegistry:
    """Alias of :func:`get_event_handler_registry` (mirrors ``get_hooks``)."""
    return _default_handlers


def register_event_handler(
    spec: EventHandlerSpec,
    fn: Callable[..., Awaitable[object]],
    *,
    module: str | None = None,
) -> Callable[..., Awaitable[object]]:
    """Register ``fn`` on the default handler registry."""
    return _default_handlers.register(spec, fn, module=module)


def freeze_event_handlers() -> None:
    """Lock the default handler registry (no module order: import order)."""
    _default_handlers.freeze(module_order=[])


def discover_event_handlers(
    source: object,
) -> list[tuple[EventHandlerSpec, Callable[..., Awaitable[object]]]]:
    """Every ``@on_event`` function defined in ``source`` module."""
    found: list[tuple[EventHandlerSpec, Callable[..., Awaitable[object]]]] = []
    try:
        namespace = vars(source)
    except TypeError:
        return found
    for member in namespace.values():
        spec = getattr(member, HANDLER_SPEC_ATTRIBUTE, None)
        if isinstance(spec, EventHandlerSpec) and callable(member):
            found.append((spec, cast("Callable[..., Awaitable[object]]", member)))
    return found
