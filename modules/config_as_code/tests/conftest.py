"""Shared setup for the config_as_code module tests (issue #224).

The engine and API suites reuse the platform ``t99.Widget`` scratch
fixture (``apps/api/tests/scratch.py``) instead of duplicating it:
platform suites must not require any business module, and neither must
this module's tests. Inserting the directory keeps ``from scratch import
...`` working when the module suite runs alone
(``pytest modules/config_as_code/tests``).

The CLI suite needs the operator ``CliRunner`` fixtures (``runner``,
``clean``, ``cli_env``) from the ``erp`` CLI tests; they are defined
here against the branch-stack environment so the module suite stays
self-contained.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

_API_TESTS = Path(__file__).resolve().parents[3] / "apps" / "api" / "tests"
if str(_API_TESTS) not in sys.path:
    sys.path.insert(0, str(_API_TESTS))

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL",
    "postgresql://erp_engine:postgres@127.0.0.1:54322/postgres",
)
SUPABASE_URL = os.environ.get("SUPABASE_URL", "http://127.0.0.1:54321").rstrip("/")
SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    """CliRunner with terminal-independent output (CI sets FORCE_COLOR=1)."""
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("FORCE_COLOR", "0")
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setenv("COLUMNS", "200")
    return CliRunner()


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _clean_text(output: str | None) -> str:
    """Strip ANSI codes and collapse whitespace so assertions ignore layout."""
    return re.sub(r"\s+", " ", _ANSI_RE.sub("", output or "")).strip()


@pytest.fixture
def clean() -> Callable[[str | None], str]:
    """Assertion helper: terminal-independent text of CLI output."""
    return _clean_text


@pytest.fixture
def admin_dsn() -> str:
    return ADMIN_DSN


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


@pytest.fixture(autouse=True)
def _close_engine_pools() -> Iterator[None]:
    """Close process pools after each test (event loops are per-test)."""
    yield
    try:
        import asyncio

        from erp_core.db import close_pool

        asyncio.run(close_pool())
    except Exception:
        pass
