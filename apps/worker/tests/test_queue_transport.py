"""Transport-level tests for the built-in Postgres queue (issue #325).

``supabase/tests/053_queue_functions_test.sql`` covers send/read/vt/archive
and crash-replay in pgTAP; two-session concurrency lives here: these tests
exercise the transport the way the worker uses it (worker/engine connections,
``asyncio.gather`` concurrency) and guard the exact SQL the worker sends.
A dedicated ``tq_transport`` queue keeps global
reads off the shared queues: ``queue.read`` bumps ``vt`` on everything it
touches, so tests never read other suites' messages.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_worker.runner import resolve_engine_dsn

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
WORKER_DSN = os.environ.get(
    "WORKER_DATABASE_URL",
    "postgresql://erp_worker:postgres@127.0.0.1:54322/postgres",
)
ENGINE_DSN = resolve_engine_dsn(WORKER_DSN)

pytestmark = pytest.mark.db

QUEUE = "tq_transport"


@pytest_asyncio.fixture(scope="module", autouse=True)
async def transport_queue() -> AsyncIterator[None]:
    """Create the dedicated queue once; drop it and its registry row after."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute("SELECT queue.create($1)", QUEUE)
        yield
    finally:
        # Tables and the registry row must go: 007 asserts exactly the
        # four platform queues, so no trace may survive the suite.
        await admin.execute(f"DROP TABLE IF EXISTS queue.q_{QUEUE}")
        await admin.execute(f"DROP TABLE IF EXISTS queue.a_{QUEUE}")
        await admin.execute("DELETE FROM queue.queues WHERE name = $1", QUEUE)
        await admin.close()


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def worker() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(WORKER_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ENGINE_DSN)
    try:
        yield connection
    finally:
        await connection.close()


class ProbeSeed:
    """Tracks one test's messages for cleanup (the suite shares one queue)."""

    def __init__(self, admin: asyncpg.Connection, marker: str) -> None:
        self._admin = admin
        self.marker = marker
        self.msg_ids: list[int] = []

    async def send(
        self, worker_conn: asyncpg.Connection, payload: dict[str, Any] | None = None, delay: int = 0
    ) -> int:
        body = {"t": self.marker, "payload": dict(payload) if payload else {}}
        msg_id = await worker_conn.fetchval(
            "SELECT queue.send($1::text, $2::jsonb, $3::integer)",
            QUEUE,
            json.dumps(body),
            delay,
        )
        assert isinstance(msg_id, int)
        self.msg_ids.append(msg_id)
        return msg_id

    async def my_messages(self) -> list[asyncpg.Record]:
        rows: list[asyncpg.Record] = await self._admin.fetch(
            f"SELECT msg_id, message FROM queue.q_{QUEUE} WHERE message->>'t' = $1",  # noqa: S608 QUEUE is a module constant, not user input
            self.marker,
        )
        return rows

    async def queued_vt(self, msg_id: int) -> datetime:
        vt = await self._admin.fetchval(f"SELECT vt FROM queue.q_{QUEUE} WHERE msg_id = $1", msg_id)  # noqa: S608 QUEUE is a module constant, not user input
        assert isinstance(vt, datetime)
        return vt

    async def cleanup(self) -> None:
        # Delete, not archive: the archive table would grow on every run.
        for msg_id in self.msg_ids:
            await self._admin.execute("SELECT queue.delete($1, $2::bigint)", QUEUE, msg_id)


@pytest_asyncio.fixture
async def seed(admin: asyncpg.Connection) -> AsyncIterator[ProbeSeed]:
    state = ProbeSeed(admin, f"tq-{uuid.uuid4().hex[:12]}")
    try:
        yield state
    finally:
        await state.cleanup()


def _body(row: asyncpg.Record) -> dict[str, Any]:
    message = row["message"]
    return json.loads(message) if isinstance(message, str) else dict(message)


async def _read_mine(worker_conn: asyncpg.Connection, marker: str) -> list[asyncpg.Record]:
    rows = await worker_conn.fetch(
        "SELECT msg_id, read_ct, message FROM queue.read($1, $2, $3)",
        QUEUE,
        60,
        50,
    )
    return [row for row in rows if _body(row).get("t") == marker]


async def test_send_read_roundtrip(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    msg_id = await seed.send(worker, {"hello": "world"})

    rows = await _read_mine(worker, seed.marker)

    assert [row["msg_id"] for row in rows] == [msg_id]
    assert rows[0]["read_ct"] == 1
    assert _body(rows[0]) == {"t": seed.marker, "payload": {"hello": "world"}}


async def test_read_claims_oldest_first(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    sent = [await seed.send(worker, {"n": n}) for n in range(3)]

    rows = await _read_mine(worker, seed.marker)

    assert [row["msg_id"] for row in rows] == sent


async def test_visibility_timeout_redelivers(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    msg_id = await seed.send(worker)

    first = await worker.fetch("SELECT msg_id, read_ct FROM queue.read($1, $2, $3)", QUEUE, 1, 50)
    assert msg_id in [row["msg_id"] for row in first]

    assert await _read_mine(worker, seed.marker) == []

    await asyncio.sleep(1.2)
    again = await _read_mine(worker, seed.marker)
    assert [(row["msg_id"], row["read_ct"]) for row in again] == [(msg_id, 2)]


async def test_delayed_send_stays_invisible(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    msg_id = await seed.send(worker, delay=120)

    assert await _read_mine(worker, seed.marker) == []
    assert await seed.queued_vt(msg_id) > datetime.now(UTC)

    assert await worker.fetchval("SELECT queue.delete($1, $2::bigint)", QUEUE, msg_id) is True


async def test_concurrent_readers_split_messages(seed: ProbeSeed) -> None:
    second = await asyncpg.connect(WORKER_DSN)
    first = await asyncpg.connect(WORKER_DSN)
    try:
        sent = [await seed.send(first, {"n": n}) for n in range(6)]

        # Non-blocking skip: A holds 3 claimed rows in an open transaction;
        # B must return exactly the other 3 at once instead of blocking on
        # A's locks (a blocking FOR UPDATE would hit the statement timeout
        # and fail this test). B reads with vt 0 so its probe leaves every
        # row visible for the split below.
        await second.execute("SET statement_timeout = '2s'")
        tx = first.transaction()
        await tx.start()
        try:
            held = await first.fetch("SELECT msg_id FROM queue.read($1, $2, $3)", QUEUE, 60, 3)
            assert len(held) == 3
            peer_rows = await second.fetch(
                "SELECT msg_id FROM queue.read($1, $2, $3)", QUEUE, 0, 50
            )
            assert sorted(row["msg_id"] for row in peer_rows) == sorted(
                set(sent) - {row["msg_id"] for row in held}
            )
        finally:
            await tx.rollback()

        # Disjoint and complete: concurrent readers split everything.
        first_rows, second_rows = await asyncio.gather(
            _read_mine(first, seed.marker),
            _read_mine(second, seed.marker),
        )
        got = [row["msg_id"] for row in (*first_rows, *second_rows)]
        assert len(got) == 6
        assert set(got) == set(sent)
        # Everything is claimed: a third read finds nothing of mine.
        assert await _read_mine(first, seed.marker) == []
    finally:
        await first.close()
        await second.close()


async def test_archive_moves_to_archive_table(
    worker: asyncpg.Connection, admin: asyncpg.Connection, seed: ProbeSeed
) -> None:
    msg_id = await seed.send(worker, {"k": "v"})
    seed.msg_ids.remove(msg_id)

    assert await worker.fetchval("SELECT queue.archive($1, $2::bigint)", QUEUE, msg_id) is True
    assert (
        await admin.fetchval(f"SELECT count(*) FROM queue.q_{QUEUE} WHERE msg_id = $1", msg_id) == 0  # noqa: S608 QUEUE is a module constant, not user input
    )
    archived = await admin.fetchrow(
        f"SELECT msg_id, read_ct, message FROM queue.a_{QUEUE} WHERE msg_id = $1",  # noqa: S608 QUEUE is a module constant, not user input
        msg_id,
    )
    assert archived is not None
    assert _body(archived) == {"t": seed.marker, "payload": {"k": "v"}}
    assert await worker.fetchval("SELECT queue.archive($1, $2::bigint)", QUEUE, msg_id) is False


async def test_pop_takes_oldest_and_reports_empty(
    worker: asyncpg.Connection, admin: asyncpg.Connection, seed: ProbeSeed
) -> None:
    # pop stays owner-only (the worker cannot silently drop messages).
    await seed.send(worker, {"n": 1})
    await seed.send(worker, {"n": 2})

    popped = await admin.fetchrow("SELECT msg_id, message FROM queue.pop($1)", QUEUE)
    assert popped is not None
    assert _body(popped)["payload"] == {"n": 1}
    assert await admin.fetch("SELECT msg_id FROM queue.pop($1)", QUEUE) != []
    assert await admin.fetch("SELECT msg_id FROM queue.pop($1)", QUEUE) == []


async def test_unknown_queue_rejected(worker: asyncpg.Connection) -> None:
    with pytest.raises(asyncpg.PostgresError) as exc:
        await worker.fetchval("SELECT queue.send('no_such_queue', '{}')")
    assert exc.value.sqlstate == "22023"
    with pytest.raises(asyncpg.PostgresError) as exc:
        await worker.fetch("SELECT * FROM queue.read('no_such_queue', 60, 10)")
    assert exc.value.sqlstate == "22023"
    with pytest.raises(asyncpg.PostgresError) as exc:
        await worker.fetchval("SELECT queue.archive('no_such_queue', 1)")
    assert exc.value.sqlstate == "22023"
    with pytest.raises(asyncpg.PostgresError) as exc:
        await worker.fetchval("SELECT queue.delete('no_such_queue', 1)")
    assert exc.value.sqlstate == "22023"


async def test_engine_cannot_read_and_worker_cannot_pop(
    worker: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    with pytest.raises(asyncpg.PostgresError) as exc:
        await engine.fetch("SELECT * FROM queue.read('default', 60, 10)")
    assert exc.value.sqlstate == "42501"
    with pytest.raises(asyncpg.PostgresError) as exc:
        await worker.fetch("SELECT * FROM queue.pop('default')")
    assert exc.value.sqlstate == "42501"
    with pytest.raises(asyncpg.PostgresError) as exc:
        await worker.fetchval("SELECT queue.create('tq_nope')")
    assert exc.value.sqlstate == "42501"
