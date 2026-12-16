"""The kernel access and tenancy guards are registered at every startup (issue #360).

Each check runs in a fresh interpreter that imports only :mod:`erp_core.data`
and then one entry point's startup (API app factory, CLI builder, worker
module), so no other test's imports can register the guards for it. Every
guard must then be registered exactly once: registration is idempotent.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

_CHECK = textwrap.dedent(
    """
    import erp_core.data
    from erp_core.data import write_hooks

    {startup}

    from erp_core.kernel.access_guards import KERNEL_GUARDS, register_kernel_guards

    register_kernel_guards()  # a second call changes nothing
    for table, when, hook in KERNEL_GUARDS:
        found = [
            entry
            for entry in write_hooks.registrations(table.name, when)
            if entry.hook is hook and entry.module is None
        ]
        assert len(found) == 1, (table.name, when, hook.__name__, len(found))
    print("registered", len(KERNEL_GUARDS))
    """
)

_STARTUPS = {
    "api": "from erp_api.main import create_app\ncreate_app()",
    "cli": "from erp_cli.cli import build_cli\nbuild_cli()",
    "worker": "import erp_worker.main",
}


@pytest.mark.parametrize("entry_point", sorted(_STARTUPS))
def test_startup_registers_every_kernel_guard_once(entry_point: str) -> None:
    code = _CHECK.format(startup=_STARTUPS[entry_point])
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().startswith("registered")


def test_importing_only_the_data_layer_registers_nothing() -> None:
    """The guards come from startup (or :mod:`erp_core.tables`), not from ``erp_core.data``."""
    code = textwrap.dedent(
        """
        import erp_core.data
        from erp_core.data import write_hooks
        assert not write_hooks.has_hooks("core.user_role")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr[-2000:]
