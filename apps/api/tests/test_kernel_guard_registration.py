"""Every startup registers the kernel access and tenancy guards (issue #360).

Importing :mod:`erp_core.tables` registers the guards too, so each check
first removes every kernel guard from the registry, then runs one entry
point's startup (API app factory, CLI builder, worker ``run``) in a fresh
interpreter and asserts each guard is back exactly once. A startup that
dropped its ``register_kernel_guards()`` call fails here.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

_CHECK = textwrap.dedent(
    """
    import asyncio

    from erp_core.data import write_hooks
    from erp_core.kernel.access_guards import KERNEL_GUARDS

    def registered(hook, table, when):
        return [
            entry
            for entry in write_hooks.registrations(table.name, when)
            if entry.hook is hook and entry.module is None
        ]

    for table, when, hook in KERNEL_GUARDS:
        for entry in registered(hook, table, when):
            entry.remove()
    assert not any(registered(hook, table, when) for table, when, hook in KERNEL_GUARDS)

    {startup}

    for table, when, hook in KERNEL_GUARDS:
        found = registered(hook, table, when)
        assert len(found) == 1, (table.name, when, hook.__name__, len(found))
    print("registered", len(KERNEL_GUARDS))
    """
)

_WORKER = """
import erp_worker.main as worker

class Started(Exception):
    pass

def stop(*args, **kwargs):
    raise Started  # the guards are registered before module discovery

worker.discover_modules = stop
try:
    asyncio.run(worker.run())
except Started:
    pass
"""

#: Each startup runs twice: the second call must not register a duplicate.
_STARTUPS = {
    "api": "from erp_api.main import create_app\ncreate_app()\ncreate_app()",
    "cli": "from erp_cli.cli import build_cli\nbuild_cli()\nbuild_cli()",
    "worker": _WORKER,
}


@pytest.mark.parametrize("entry_point", sorted(_STARTUPS))
def test_startup_registers_every_kernel_guard_once(entry_point: str) -> None:
    code = _CHECK.format(startup=textwrap.dedent(_STARTUPS[entry_point]))
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().startswith("registered")
