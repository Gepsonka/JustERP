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

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)
AUTH_URL = os.environ.get("AUTH_INTERNAL_URL", "http://127.0.0.1:8002").rstrip("/")
INTERNAL_SECRET = os.environ.get("AUTH_INTERNAL_SECRET", "")


@functools.lru_cache(maxsize=1)
def _auth_reachable() -> bool:
    """Probe the auth sidecar once per session (local stack only)."""
    if not INTERNAL_SECRET:
        return False
    try:
        request = urllib.request.Request(
            f"{AUTH_URL}/internal/v1/config",
            headers={"Authorization": f"Bearer {INTERNAL_SECRET}"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return bool(response.status == 200)
    except OSError:
        return False


@pytest.fixture(scope="session")
def needs_auth() -> None:
    """Skip tenant-login tests when the local auth sidecar is not running."""
    if not _auth_reachable():
        pytest.skip(
            "auth sidecar unreachable; start apps/auth (AUTH_INTERNAL_URL, AUTH_INTERNAL_SECRET)"
            " for tenant login tests"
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
#: The borders rich draws around errors; a wrapped message has them in the middle.
_BOX_RE = re.compile(r"[\u2500-\u257f]")


def clean_text(output: str | None) -> str:
    """Strip ANSI codes and box borders, collapse whitespace: assertions ignore layout."""
    return re.sub(r"\s+", " ", _BOX_RE.sub("", _ANSI_RE.sub("", output or ""))).strip()


@pytest.fixture(scope="session")
def clean() -> Callable[[str | None], str]:
    """Assertion helper: terminal-independent text of CLI output."""
    return clean_text


@pytest.fixture(scope="session")
def admin_dsn() -> str:
    return ADMIN_DSN


@pytest.fixture
def engine_dsn() -> str:
    return ENGINE_DSN


@pytest.fixture(scope="session")
def auth_admin() -> tuple[str, str]:
    return (AUTH_URL, INTERNAL_SECRET)


@pytest.fixture
def cli_env() -> dict[str, str]:
    """Full operator environment for CliRunner.invoke(..., env=cli_env)."""
    return {
        "DATABASE_URL": ADMIN_DSN,
        "AUTH_INTERNAL_URL": AUTH_URL,
        "AUTH_INTERNAL_SECRET": INTERNAL_SECRET,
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
