"""Controller + mixin registries (extend, never fork)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T", bound=type)
F = TypeVar("F", bound=Callable[..., Any])

_controllers: dict[str, type] = {}
_mixins: dict[str, list[type]] = {}


def controller(entity: str) -> Callable[[T], T]:
    def deco(cls: T) -> T:
        _controllers[entity] = cls
        return cls

    return deco


def extends(entity: str) -> Callable[[T], T]:
    def deco(cls: T) -> T:
        _mixins.setdefault(entity, []).append(cls)
        return cls

    return deco


def computed(field: str, **kwargs: Any) -> Callable[[F], F]:
    def deco(fn: F) -> F:
        fn._computed_field = field  # type: ignore[attr-defined]  # registry marker set by decorator
        fn._computed_kwargs = kwargs  # type: ignore[attr-defined]  # registry marker set by decorator
        return fn

    return deco
