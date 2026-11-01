"""Shared fixtures for the erp CLI test-suite (issue #20).

Test modules never import from here: pytest injects these fixtures by name,
which keeps collection working without packaging the tests directory.
"""

from __future__ import annotations

import asyncio
import functools
import os
import re
import urllib.request
from collections.abc import Callable, Iterator

import pytest
from erp_cli.common import repo_root
from erp_cli.modules import _ensure_many
from typer.testing import CliRunner

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL",
    "postgresql://erp_engine:postgres@127.0.0.1:54322/postgres",
)
SUPABASE_URL = os.environ.get("SUPABASE_URL", "http://127.0.0.1:54321").rstrip("/")
SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")


@functools.lru_cache(maxsize=1)
def _auth_reachable() -> bool:
    """Probe the Auth Admin API once per session (local stack only)."""
    if not SERVICE_KEY:
        return False
    try:
        request = urllib.request.Request(
            f"{SUPABASE_URL}/auth/v1/health", headers={"apikey": SERVICE_KEY}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return bool(response.status == 200)
    except OSError:
        return False


@pytest.fixture(scope="session")
def needs_auth() -> None:
    """Skip tenant-login tests when the local Auth service is not running."""
    if not _auth_reachable():
        pytest.skip(
            "Supabase Auth Admin API unreachable; run `supabase start` for tenant login tests"
        )


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    """CliRunner with terminal-independent output (CI sets FORCE_COLOR=1)."""
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("FORCE_COLOR", "0")
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setenv("COLUMNS", "200")
    return CliRunner()


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def clean_text(output: str | None) -> str:
    """Strip ANSI codes and collapse whitespace so assertions ignore layout."""
    return re.sub(r"\s+", " ", _ANSI_RE.sub("", output or "")).strip()


@pytest.fixture
def clean() -> Callable[[str | None], str]:
    """Assertion helper: terminal-independent text of CLI output."""
    return clean_text


@pytest.fixture
def admin_dsn() -> str:
    return ADMIN_DSN


@pytest.fixture
def engine_dsn() -> str:
    return ENGINE_DSN


@pytest.fixture(scope="session")
def auth_admin() -> tuple[str, str]:
    return (SUPABASE_URL, SERVICE_KEY)


@pytest.fixture
def cli_env() -> dict[str, str]:
    """Full operator environment for CliRunner.invoke(..., env=cli_env)."""
    return {
        "DATABASE_URL": ADMIN_DSN,
        "ENGINE_DATABASE_URL": ENGINE_DSN,
        "SUPABASE_URL": SUPABASE_URL,
        "SUPABASE_SERVICE_ROLE_KEY": SERVICE_KEY,
        "NO_COLOR": "1",
        "FORCE_COLOR": "0",
        "TERM": "dumb",
        "COLUMNS": "200",
    }


@pytest.fixture(scope="session")
def installed() -> list[str]:
    """Ensure crm is migrated and synced (idempotent; shared local DB)."""
    names = ["crm"]
    asyncio.run(_ensure_many(names, ADMIN_DSN, repo_root()))
    return names


@pytest.fixture(autouse=True)
def _close_engine_pools() -> Iterator[None]:
    """Close process pools after each test (event loops are per-test)."""
    yield
    try:
        from erp_core.db import close_pool

        asyncio.run(close_pool())
    except Exception:
        pass
