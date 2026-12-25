"""Pytest plugin: the tenant SQL guard enforced, sign-in data from the identity database.

Registered as a ``pytest11`` entry point of ``erp-core``, so every suite that
has the kernel installed (kernel, API, worker, MCP, modules, CLI) checks each
statement it runs on a tenant connection (issue #343,
:mod:`erp_core.data.connection`). Subprocesses the tests start (a live API
server) inherit the setting through the environment.

It also installs :class:`erp_core.testing.identity.DatabaseIdentityDirectory`
as the engine's identity directory (issue #362): the suites read sign-in data
from the identity database instead of a running sidecar. A suite that needs
another directory sets its own with :func:`erp_core.identity.set_identity_directory`.

Apps the suites build never bind the stack's ``ENGINE_INTERNAL_PORT`` (the
API's internal listener, #362): a running API of the same stack holds it,
and its bind failure would stop every app the tests start. Tests of the
listener pass their own address (port 0).
"""

from __future__ import annotations

import os

import pytest

from erp_core.data.connection import GUARD_ENV


def pytest_configure(config: pytest.Config) -> None:
    """Enforce the SQL guard, read sign-in data from the identity database, bind no stack port."""
    del config  # required hook argument; pytest matches it by name
    os.environ.setdefault(GUARD_ENV, "enforce")
    os.environ.pop("ENGINE_INTERNAL_PORT", None)
    from erp_core.identity import set_identity_directory
    from erp_core.testing.identity import DatabaseIdentityDirectory

    set_identity_directory(DatabaseIdentityDirectory())
