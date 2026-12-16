"""Pytest plugin: run every test suite with the tenant SQL guard enforced.

Registered as a ``pytest11`` entry point of ``erp-core``, so every suite that
has the kernel installed (kernel, API, worker, MCP, modules, CLI) checks each
statement it runs on a tenant connection (issue #343,
:mod:`erp_core.data.connection`). Subprocesses the tests start (a live API
server) inherit the setting through the environment.
"""

from __future__ import annotations

import os

import pytest

from erp_core.data.connection import GUARD_ENV


def pytest_configure(config: pytest.Config) -> None:
    """Default the tenant SQL guard to ``enforce`` for the whole test session."""
    del config  # required hook argument; pytest matches it by name
    os.environ.setdefault(GUARD_ENV, "enforce")
