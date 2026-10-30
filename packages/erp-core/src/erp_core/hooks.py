"""Hook registry: sync hooks run inside the transaction (<50ms, no I/O)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, ParamSpec

P = ParamSpec("P")

_registry: dict[tuple[str, str], list[tuple[int, Callable[..., Awaitable[None]]]]] = {}


def hook(
    entity: str, event: str, priority: int = 100
) -> Callable[[Callable[P, Awaitable[None]]], Callable[P, Awaitable[None]]]:
    def deco(
        fn: Callable[P, Awaitable[None]],
    ) -> Callable[P, Awaitable[None]]:
        # Stamped for erp_core.modules BoundHooks.load(), which attributes the
        # hook to the registering module; the tuple shape is (entity, event, priority).
        fn.__hook_spec__ = (entity, event, priority)  # type: ignore[attr-defined]  # spec marker set by decorator
        _registry.setdefault((entity, event), []).append((priority, fn))
        _registry[(entity, event)].sort(key=lambda t: t[0])
        return fn

    return deco


def get_hooks(entity: str, event: str) -> list[Callable[..., Awaitable[None]]]:
    return [fn for _, fn in _registry.get((entity, event), [])]


async def run_hooks(entity: str, event: str, *args: Any, **kwargs: Any) -> None:
    for fn in get_hooks(entity, event):
        await fn(*args, **kwargs)
