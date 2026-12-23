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
"""

from __future__ import annotations

import os

import pytest

from erp_core.data.connection import GUARD_ENV


def pytest_configure(config: pytest.Config) -> None:
    """Enforce the tenant SQL guard and read sign-in data from the identity database."""
    del config  # required hook argument; pytest matches it by name
    os.environ.setdefault(GUARD_ENV, "enforce")
    from erp_core.identity import set_identity_directory
    from erp_core.testing.identity import DatabaseIdentityDirectory

    set_identity_directory(DatabaseIdentityDirectory())
