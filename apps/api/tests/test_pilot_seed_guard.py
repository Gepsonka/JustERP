"""Seed-guard pins (issue #290 follow-up to #58).

``pilot_seed._check_database_url`` refuses non-local hosts and the
shared development databases (``justerp``, ``justerp_dev``), so a shell that exported the main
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


def test_seed_guard_refuses_shared_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared development databases are refused on loopback."""
    monkeypatch.delenv("PILOT_ALLOW_SHARED_STACK", raising=False)
    for database in ("justerp", "justerp_dev"):
        with pytest.raises(SystemExit, match="shared dev stack"):
            _check_database_url(f"postgresql://postgres:postgres@127.0.0.1:55432/{database}")


def test_seed_guard_refuses_the_legacy_dev_stack_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """The legacy dev stack (port 54322) is refused whatever the database name."""
    monkeypatch.delenv("PILOT_ALLOW_SHARED_STACK", raising=False)
    with pytest.raises(SystemExit, match="shared dev stack port 54322"):
        _check_database_url("postgresql://postgres:postgres@127.0.0.1:54322/postgres")


def test_seed_guard_allows_private_stacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any other loopback database (per-ticket databases, scratch databases) passes."""
    monkeypatch.delenv("PILOT_ALLOW_SHARED_STACK", raising=False)
    _check_database_url("postgresql://postgres:postgres@127.0.0.1:55432/justerp_issue_328")
    _check_database_url("postgresql://postgres:postgres@localhost:5433/postgres")
    _check_database_url("postgresql://postgres:postgres@localhost/postgres")


def test_seed_guard_override_allows_shared_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    """``PILOT_ALLOW_SHARED_STACK=1`` opts explicitly into the shared databases."""
    monkeypatch.setenv("PILOT_ALLOW_SHARED_STACK", "1")
    _check_database_url("postgresql://postgres:postgres@127.0.0.1:55433/justerp")
    _check_database_url("postgresql://postgres:postgres@db.example.com:5432/postgres")
