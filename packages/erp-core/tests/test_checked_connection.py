"""A commit that Postgres rolled back, or whose outcome is unknown (#409, #418)."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data.checked import CheckedConnection, TransactionRolledBackError
from erp_core.data.publish import publish, publishing_transaction
from erp_core.db import CommitOutcomeUnknownError, settled_transaction

pytestmark = pytest.mark.db

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@pytest_asyncio.fixture
async def connection() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(DSN, connection_class=CheckedConnection)
    await connection.execute("CREATE TEMP TABLE t418 (n int)")
    try:
        yield connection
    finally:
        connection.terminate()


async def _rows(connection: asyncpg.Connection) -> int:
    count = await connection.fetchval("SELECT count(*) FROM t418")
    return int(count)


async def _swallow_an_error(connection: asyncpg.Connection) -> None:
    await connection.execute("INSERT INTO t418 VALUES (1)")
    with contextlib.suppress(asyncpg.DivisionByZeroError):
        await connection.execute("SELECT 1 / 0")


def _plain(connection: asyncpg.Connection) -> Any:
    return connection.transaction()


@pytest.mark.parametrize("begin", [_plain, publishing_transaction])
async def test_a_swallowed_error_fails_the_commit(
    connection: asyncpg.Connection, begin: Callable[..., AbstractAsyncContextManager[Any]]
) -> None:
    with pytest.raises(TransactionRolledBackError):
        async with begin(connection):
            await _swallow_an_error(connection)
    assert await _rows(connection) == 0
    # The connection is usable again.
    async with begin(connection):
        await connection.execute("INSERT INTO t418 VALUES (2)")
    assert await _rows(connection) == 1


async def test_an_error_in_a_savepoint_does_not(connection: asyncpg.Connection) -> None:
    async with connection.transaction():
        await connection.execute("INSERT INTO t418 VALUES (1)")
        with contextlib.suppress(asyncpg.DivisionByZeroError):
            async with connection.transaction():
                await connection.execute("SELECT 1 / 0")
    assert await _rows(connection) == 1


async def test_a_rollback_is_not_a_failed_commit(connection: asyncpg.Connection) -> None:
    with pytest.raises(KeyError):
        async with connection.transaction():
            raise KeyError
    await connection.execute("BEGIN; ROLLBACK")


async def test_cancelling_a_publishing_commit_still_saves_and_publishes(
    connection: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    committing, proceed = asyncio.Event(), asyncio.Event()
    published: list[str] = []
    execute = CheckedConnection.execute

    async def _slow_commit(self: CheckedConnection, query: str, *args: Any, **options: Any) -> str:
        if query == "COMMIT;":
            committing.set()
            await proceed.wait()
        return await execute(self, query, *args, **options)

    async def _record(_raw: object, messages: list[tuple[str, str]]) -> None:
        published.extend(channel for channel, _ in messages)

    monkeypatch.setattr(CheckedConnection, "execute", _slow_commit)
    monkeypatch.setattr("erp_core.data.publish._send", _record)

    async def _save() -> None:
        async with publishing_transaction(connection):
            await connection.execute("INSERT INTO t418 VALUES (1)")
            await publish(connection, "t409")

    task = asyncio.create_task(_save())
    async with asyncio.timeout(10):
        await committing.wait()
    task.cancel()
    await asyncio.wait({task}, timeout=0.1)
    assert not task.done(), "the commit was interrupted"
    proceed.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await _rows(connection) == 1
    assert published == ["t409"]


def _break_commit(
    monkeypatch: pytest.MonkeyPatch, *, before: bool, then: Callable[[], None] = lambda: None
) -> None:
    """Lose the connection's answer to the ``COMMIT``: before or after it took effect."""
    execute = CheckedConnection.execute

    async def _broken(self: CheckedConnection, query: str, *args: Any, **options: Any) -> str:
        if query != "COMMIT;":
            return await execute(self, query, *args, **options)
        if not before:
            await execute(self, query, *args, **options)
        else:
            self.terminate()
        then()
        raise asyncpg.ConnectionDoesNotExistError("connection was closed")

    monkeypatch.setattr(CheckedConnection, "execute", _broken)


async def test_a_settled_commit_that_went_through_is_a_success(
    connection: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_commit(monkeypatch, before=False)
    async with settled_transaction(connection, DSN):
        await connection.execute("INSERT INTO t418 VALUES (1)")
    assert await _rows(connection) == 1


async def test_a_settled_commit_that_did_not_raises_its_error(
    connection: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_commit(monkeypatch, before=True)
    with pytest.raises(asyncpg.ConnectionDoesNotExistError):
        async with settled_transaction(connection, DSN):
            await connection.execute("INSERT INTO t418 VALUES (1)")


async def test_a_settled_commit_nobody_can_check_is_unknown(
    connection: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _down(*_: object, **__: object) -> None:
        raise ConnectionRefusedError

    _break_commit(
        monkeypatch, before=False, then=lambda: monkeypatch.setattr(asyncpg, "connect", _down)
    )
    with pytest.raises(CommitOutcomeUnknownError):
        async with settled_transaction(connection, DSN):
            await connection.execute("INSERT INTO t418 VALUES (1)")


async def test_settling_waits_for_a_commit_still_in_progress(
    connection: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server process may still be committing after its client connection broke."""
    execute = CheckedConnection.execute
    finishing: list[asyncio.Task[str]] = []

    async def _slow(self: CheckedConnection, query: str, *args: Any, **options: Any) -> str:
        if query != "COMMIT;":
            return await execute(self, query, *args, **options)

        async def _finish() -> str:
            await asyncio.sleep(0.4)
            return await execute(self, query)

        finishing.append(asyncio.create_task(_finish()))
        raise asyncpg.ConnectionDoesNotExistError("connection was closed")

    monkeypatch.setattr(CheckedConnection, "execute", _slow)
    async with settled_transaction(connection, DSN):
        await connection.execute("INSERT INTO t418 VALUES (1)")
    assert finishing[0].done()
    assert await _rows(connection) == 1
