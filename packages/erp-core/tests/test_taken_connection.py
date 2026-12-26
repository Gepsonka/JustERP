"""A connection taken away from a handler that will not stop (issue #403)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg
import pytest
from erp_core.data import TenantConnection
from erp_core.data import connection as connection_module


class _Open:
    """Stands in for a raw connection, its statements and its transactions."""

    async def prepare(self, _query: str) -> _Open:
        return self

    def transaction(self) -> _Open:
        return self

    def cursor(self, _query: str) -> _Open:
        return self

    async def fetchval(self, *_args: Any) -> int:
        return 1

    async def start(self) -> None:
        pass


async def _enter(manager: Any) -> None:
    async with manager:
        pass


async def _iterate(rows: Any) -> None:
    async for _ in rows:
        pass


@pytest.fixture
def raw() -> _Open:
    return _Open()


@pytest.fixture
async def calls(raw: _Open) -> dict[str, Callable[[], Awaitable[Any]]]:
    """What a handler can still call once its connection was taken away."""
    connection = TenantConnection(raw, uuid.uuid4())
    wrapped_again = TenantConnection(connection, connection.tenant_id)
    statement = await connection.prepare("SELECT 1")
    transaction = wrapped_again.transaction()
    assert await statement.fetchval() == 1

    assert connection.take_away() is raw

    return {
        "query": lambda: connection.fetchval("SELECT 1"),
        "query of a second wrapper": lambda: wrapped_again.fetchval("SELECT 1"),
        "transaction": lambda: _enter(connection.transaction()),
        "cursor": lambda: _iterate(connection.cursor("SELECT 1")),
        "anything else": connection.reload_schema_state,
        "statement it holds": statement.fetchval,
        "transaction it holds": transaction.start,
    }


@pytest.mark.parametrize(
    "call",
    [
        "query",
        "query of a second wrapper",
        "transaction",
        "cursor",
        "anything else",
        "statement it holds",
        "transaction it holds",
    ],
)
async def test_every_call_waits_and_is_refused(
    calls: dict[str, Callable[[], Awaitable[Any]]], call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", pause)
    with pytest.raises(asyncpg.InterfaceError, match="taken away"):
        await calls[call]()

    assert pauses == [connection_module.REFUSAL_SECONDS]
