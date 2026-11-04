"""Seed-guard pins (issue #290 follow-up to #58).

``pilot_seed._check_database_url`` refuses non-local hosts and the
shared dev stack's default ports, so a shell that exported the main
checkout's environment can never seed the pilot tenant into a database
that holds real data. ``PILOT_ALLOW_SHARED_STACK=1`` overrides
explicitly (CI pins it for the throwaway runner, see
``tools/ci/tests/test_ci_workflows.py``). Needs no database.
"""

from __future__ import annotations

import pytest
from pilot_seed import _check_database_url


def test_seed_guard_refuses_non_local_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A database hostname outside the loopback interface is refused."""
    monkeypatch.delenv("PILOT_ALLOW_SHARED_STACK", raising=False)
    with pytest.raises(SystemExit, match="non-local"):
        _check_database_url("postgresql://postgres:postgres@db.example.com:5432/postgres")


def test_seed_guard_refuses_shared_stack_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared dev stack's API and database ports are refused on loopback."""
    monkeypatch.delenv("PILOT_ALLOW_SHARED_STACK", raising=False)
    for port in (54321, 54322):
        with pytest.raises(SystemExit, match="shared dev stack"):
            _check_database_url(
                f"postgresql://postgres:postgres@127.0.0.1:{port}/postgres"
            )


def test_seed_guard_allows_private_stacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any other loopback database (branch stacks, plain ``supabase start``) passes."""
    monkeypatch.delenv("PILOT_ALLOW_SHARED_STACK", raising=False)
    _check_database_url("postgresql://postgres:postgres@127.0.0.1:58901/postgres")
    _check_database_url("postgresql://postgres:postgres@localhost:5433/postgres")
    _check_database_url("postgresql://postgres:postgres@localhost/postgres")


def test_seed_guard_override_allows_shared_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    """``PILOT_ALLOW_SHARED_STACK=1`` opts explicitly into the shared ports."""
    monkeypatch.setenv("PILOT_ALLOW_SHARED_STACK", "1")
    _check_database_url("postgresql://postgres:postgres@127.0.0.1:54322/postgres")
    _check_database_url("postgresql://postgres:postgres@db.example.com:5432/postgres")
