"""Tests for erp_core.events (ARCHITECTURE.md §10.5). Pure unit tests, no database."""

from __future__ import annotations

from typing import Any

import pytest
from erp_core.events import (
    EventHandlerRegistry,
    EventHandlerRegistryError,
    EventHandlerSpec,
    UnknownEventHandlerError,
    discover_event_handlers,
    on_event,
)


def make_registry() -> EventHandlerRegistry:
    return EventHandlerRegistry()


def test_on_event_stamps_spec_with_defaults() -> None:
    registry = make_registry()

    @on_event("sales.SalesOrder.submitted", registry=registry)
    async def notify(event: object, ctx: object) -> None:
        return None

    spec = notify.__event_handler_spec__  # type: ignore[attr-defined]
    assert isinstance(spec, EventHandlerSpec)
    assert spec.event_type == "sales.SalesOrder.submitted"
    assert spec.max_attempts == 6  # retries=5 default
    assert spec.backoff == "exponential"
    assert spec.timeout_seconds == 300.0
    assert [fn for _, fn in registry.handlers_for("sales.SalesOrder.submitted")] == [notify]


def test_on_event_options() -> None:
    registry = make_registry()

    @on_event(
        "sales.SalesOrder.submitted",
        retries=2,
        backoff="constant",
        timeout=60.0,
        priority=5,
        registry=registry,
    )
    async def notify(event: object, ctx: object) -> None:
        return None

    spec = notify.__event_handler_spec__  # type: ignore[attr-defined]
    assert (spec.max_attempts, spec.backoff) == (3, "constant")
    assert (spec.timeout_seconds, spec.priority) == (60.0, 5)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"retries": -1},
        {"timeout": 0.0},
        {"backoff": "eventually"},
    ],
)
def test_on_event_invalid_options_raise(kwargs: dict[str, Any]) -> None:
    registry = make_registry()
    with pytest.raises(ValueError):

        @on_event("sales.SalesOrder.submitted", registry=registry, **kwargs)
        async def broken(event: object, ctx: object) -> None:
            return None


def test_on_event_blank_event_type_raises() -> None:
    with pytest.raises(ValueError, match="must not be blank"):

        @on_event("  ", registry=make_registry())
        async def broken(event: object, ctx: object) -> None:
            return None


def test_handlers_for_unknown_event_is_empty() -> None:
    assert make_registry().handlers_for("nothing.happened") == []


def test_priority_beats_registration_order() -> None:
    registry = make_registry()

    @on_event("e", priority=100, registry=registry)
    async def slow(event: object, ctx: object) -> None:
        return None

    @on_event("e", priority=5, registry=registry)
    async def fast(event: object, ctx: object) -> None:
        return None

    assert [spec.priority for spec, _ in registry.handlers_for("e")] == [5, 100]


def test_module_order_breaks_priority_ties() -> None:
    registry = make_registry()

    async def from_sales(event: object, ctx: object) -> None:
        return None

    async def from_discounts(event: object, ctx: object) -> None:
        return None

    # Same priority: discounts registered first, sales still runs first.
    registry.register(EventHandlerSpec(event_type="e"), from_discounts, module="discounts")
    registry.register(EventHandlerSpec(event_type="e"), from_sales, module="sales")
    ordered = registry.freeze(module_order=["sales", "discounts"])
    assert ordered["e"] == [from_sales, from_discounts]
    assert [fn for _, fn in registry.handlers_for("e")] == [
        from_sales,
        from_discounts,
    ]


def test_freeze_rejects_unknown_module() -> None:
    registry = make_registry()

    @on_event("e", registry=registry)
    async def rogue(event: object, ctx: object) -> None:
        return None

    registry.register(EventHandlerSpec(event_type="e"), rogue, module="rogue")
    with pytest.raises(UnknownEventHandlerError, match="rogue"):
        registry.freeze(module_order=["sales"])


def test_freeze_rejects_unknown_dependency() -> None:
    registry = make_registry()
    with pytest.raises(UnknownEventHandlerError, match="ghost"):
        registry.freeze(module_order=["sales"], dependencies={"sales": ["ghost"]})


def test_frozen_registry_rejects_registrations() -> None:
    registry = make_registry()
    registry.freeze(module_order=[])
    with pytest.raises(EventHandlerRegistryError, match="frozen"):
        registry.register(EventHandlerSpec(event_type="e"), _noop)


async def _noop(event: object, ctx: object) -> None:
    return None


def test_discover_finds_decorated_functions() -> None:
    @on_event("found.event", registry=make_registry())
    async def my_handler(event: object, ctx: object) -> None:
        return None

    async def plain(event: object, ctx: object) -> None:
        return None

    module = type("handlers", (), {})()
    module.__dict__.update(my_handler=my_handler, plain=plain)

    found = discover_event_handlers(module)
    assert [(spec.event_type, fn) for spec, fn in found] == [("found.event", my_handler)]
    assert discover_event_handlers(object()) == []


def test_event_types_sorted() -> None:
    registry = make_registry()

    @on_event("zeta.event", registry=registry)
    async def first(event: object, ctx: object) -> None:
        return None

    @on_event("alpha.event", registry=registry)
    async def second(event: object, ctx: object) -> None:
        return None

    assert registry.event_types == ["alpha.event", "zeta.event"]
