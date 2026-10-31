"""Gate tests for the explicit ``crm`` requirement (issue #177).

``erp-bench`` measures the CRM sample entity, so every entry point fails
fast with a how-to-fix message where ``crm`` is not installed (for
example a core-only distribution). The database is stubbed: no test here
touches a real database.
"""

from __future__ import annotations

import pytest
from erp_bench import seed as seed_mod
from erp_bench.config import BenchConfig


class _StubConnection:
    def __init__(self, state: str | None) -> None:
        self._state = state
        self.closed = False

    async def fetchval(self, _query: object) -> str | None:
        return self._state

    async def close(self) -> None:
        self.closed = True


def _patch_connect(monkeypatch: pytest.MonkeyPatch, state: str | None) -> _StubConnection:
    stub = _StubConnection(state)

    async def _connect(_dsn: object) -> _StubConnection:
        return stub

    monkeypatch.setattr("erp_bench.seed.asyncpg.connect", _connect)
    return stub


def test_missing_message_says_how_to_fix() -> None:
    message = seed_mod.crm_missing_message("postgresql://x/db")
    assert "crm" in message
    assert "erp modules install crm" in message


@pytest.mark.asyncio
async def test_require_crm_passes_when_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _patch_connect(monkeypatch, "installed")
    await seed_mod.require_crm_installed(BenchConfig())
    assert stub.closed


@pytest.mark.asyncio
async def test_require_crm_fails_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_connect(monkeypatch, None)
    with pytest.raises(RuntimeError, match="erp modules install crm"):
        await seed_mod.require_crm_installed(BenchConfig())
