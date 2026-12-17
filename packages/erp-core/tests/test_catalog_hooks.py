"""The shared catalog-loading entry point (issues #358, #357 review).

``reload_catalog_hooks`` always reads on the caller's connection, a loader
that re-enters fails fast instead of deadlocking, and the per-loop lock
entry goes when nobody holds or waits for it. Plain unit tests: the kernel
loaders are swapped out, so the fake connections are never queried.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from erp_core.kernel import catalog_hooks
from erp_core.kernel.catalog_hooks import (
    CatalogReentryError,
    ensure_catalog_hooks,
    mark_catalog_hooks_stale,
    register_catalog_loader,
    reload_catalog_hooks,
)


@pytest.fixture(autouse=True)
def only_test_loaders() -> Iterator[None]:
    """Run only this module's loaders; put the kernel's back afterwards."""
    catalog_hooks._import_kernel_loaders()
    saved = dict(catalog_hooks._state.loaders)
    catalog_hooks._state.loaders.clear()
    try:
        yield
    finally:
        catalog_hooks._state.loaders.clear()
        catalog_hooks._state.loaders.update(saved)
        mark_catalog_hooks_stale()


def _recording(seen: list[Any], gate: asyncio.Event | None = None) -> Any:
    async def loader(connection: Any) -> Callable[[], None]:
        seen.append(connection)
        if gate is not None:
            await gate.wait()
        return lambda: None

    return loader


async def test_a_reload_reads_on_its_own_connection_after_a_queued_load() -> None:
    """A load queued first, on another connection, must not satisfy the reload."""
    seen: list[Any] = []
    gate = asyncio.Event()
    register_catalog_loader("t357-recording", _recording(seen, gate))
    holder, other, syncing = object(), object(), object()
    first = asyncio.create_task(ensure_catalog_hooks(holder))  # holds the lock
    await asyncio.sleep(0)
    queued = asyncio.create_task(ensure_catalog_hooks(other))  # waits for it
    await asyncio.sleep(0)
    reloading = asyncio.create_task(reload_catalog_hooks(syncing))  # waits behind
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(first, queued, reloading)
    assert seen[-1] is syncing


async def test_a_loader_that_reenters_fails_instead_of_deadlocking() -> None:
    async def reentering(connection: Any) -> Callable[[], None]:
        await ensure_catalog_hooks(connection)
        return lambda: None

    register_catalog_loader("t357-reentering", reentering)
    with pytest.raises(CatalogReentryError, match="loaders only read"):
        await asyncio.wait_for(ensure_catalog_hooks(object()), timeout=5)


async def test_the_lock_entry_goes_when_nobody_needs_it() -> None:
    seen: list[Any] = []
    gate = asyncio.Event()
    register_catalog_loader("t357-recording", _recording(seen, gate))
    callers = [asyncio.create_task(ensure_catalog_hooks(object())) for _ in range(3)]
    await asyncio.sleep(0)
    loop = asyncio.get_running_loop()
    assert loop in catalog_hooks._state.locks
    gate.set()
    await asyncio.gather(*callers)
    assert loop not in catalog_hooks._state.locks
    assert len(seen) == 1


def test_the_kernel_loaders_register_the_document_rules_and_the_audit() -> None:
    """A fresh process gets both kernel loaders from KERNEL_LOADERS alone."""
    script = (
        "from erp_core.kernel import catalog_hooks as c; import erp_core.tables;"
        " c._import_kernel_loaders(); print(sorted(c._state.loaders))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "['audit', 'document_rules']"
