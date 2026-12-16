"""Kernel write hooks that follow the catalog: one loading entry point (issues #357, #358).

Some kernel rules apply to tables the kernel only learns from the metadata
catalog (``meta.entity``): the document rules of every entity table
(:mod:`erp_core.kernel.document_guards`) and, with #357, the audit trail. A
*catalog loader* reads the catalog and returns how to register its hooks;
:func:`ensure_catalog_hooks` runs every loader once per process and again
after :func:`mark_catalog_hooks_stale` (a ``meta_changed`` notification, a
metadata sync, module migrations).

Every path that writes entity tables calls :func:`ensure_catalog_hooks`
before it writes: API and worker startup, every engine transaction
(:func:`erp_core.db.engine_transaction_for` and ``_for_job``), module
enablement (:func:`erp_core.modules.lifecycle.apply_enable_plan`, so
``on_install`` seeds are guarded from the CLI and the platform routes too),
the CLI's sample-data loader and the ``config_as_code`` apply. The metadata
sync calls :func:`reload_catalog_hooks` after it changed the catalog.

Loading is serialised per event loop by an :class:`asyncio.Lock` with a
re-check inside, so concurrent first calls read the catalog once. Each
loader reads first and returns an ``apply`` callable; every ``apply`` then
runs synchronously, with no ``await`` in between, so no write in the same
process sees a half-registered state. Loaders are idempotent: applying the
same catalog twice registers nothing twice.

A loader is ``async (connection) -> apply``, registered with
:func:`register_catalog_loader`. Kernel loaders live in the modules listed in
:data:`KERNEL_LOADERS`, which this module imports on first use.
"""

from __future__ import annotations

import asyncio
import importlib
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

__all__ = [
    "KERNEL_LOADERS",
    "CatalogLoader",
    "ensure_catalog_hooks",
    "mark_catalog_hooks_stale",
    "register_catalog_loader",
    "reload_catalog_hooks",
]

#: Reads the catalog on ``connection``; returns the synchronous registration.
type CatalogLoader = Callable[[Any], Awaitable[Callable[[], None]]]

#: Kernel modules whose import registers a catalog loader.
KERNEL_LOADERS: Final = ("erp_core.kernel.document_guards",)


@dataclass(slots=True)
class _State:
    loaders: dict[str, CatalogLoader] = field(default_factory=dict)
    stale: bool = True
    generation: int = 0
    imported: bool = False
    locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = field(
        default_factory=weakref.WeakKeyDictionary
    )


_state = _State()


def register_catalog_loader(name: str, loader: CatalogLoader) -> None:
    """Register (or replace) the loader called ``name``; the next ensure runs it."""
    _state.loaders[name] = loader
    mark_catalog_hooks_stale()


def mark_catalog_hooks_stale() -> None:
    """Read the catalog again on the next :func:`ensure_catalog_hooks` (metadata changed)."""
    _state.stale = True
    _state.generation += 1


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _state.locks.get(loop)
    if lock is None:
        lock = _state.locks[loop] = asyncio.Lock()
    return lock


def _import_kernel_loaders() -> None:
    if not _state.imported:
        for module in KERNEL_LOADERS:
            importlib.import_module(module)
        _state.imported = True


async def ensure_catalog_hooks(connection: Any) -> None:
    """Register every catalog loader's hooks unless this process has them current."""
    _import_kernel_loaders()
    if not _state.stale:
        return
    async with _lock():
        if not _state.stale:
            return  # another caller loaded while this one waited
        generation = _state.generation
        applies = [await loader(connection) for loader in list(_state.loaders.values())]
        for apply in applies:
            apply()
        # A change noticed while reading keeps the state stale: read again next time.
        _state.stale = _state.generation != generation


async def reload_catalog_hooks(connection: Any) -> None:
    """Read the catalog again now (after a sync or migrations changed it)."""
    mark_catalog_hooks_stale()
    await ensure_catalog_hooks(connection)
