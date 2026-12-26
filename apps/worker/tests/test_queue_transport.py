"""The job queue in Python (``erp_core.queue``, issues #325 and #361).

The ``queue.*`` SQL functions are gone; these tests pin the same semantics
on the Python module, the way the worker and engine use it (worker and
engine connections, several connections at once): send and read with a
visibility timeout, delayed sends, archive, delete and pop, create and the
name rule, unknown queues, claim crash-replay, concurrent consumers (no
double delivery) and the grant edges. A dedicated ``tq_transport`` queue
keeps reads off the shared queues: a read bumps ``vt`` on everything it
claims, so tests never read other suites' messages.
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
from erp_core import queue as job_queue
from erp_core.data import Component, ComponentAccessError, acting_as
from erp_core.queue import QueueError, QueueMessage

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WORKER_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)
ENGINE_DSN = WORKER_DSN

pytestmark = pytest.mark.db

QUEUE = "tq_transport"


async def _drop_queue(admin: asyncpg.Connection, name: str) -> None:
    await admin.execute(f'DROP TABLE IF EXISTS queue."q_{name}"')
    await admin.execute(f'DROP TABLE IF EXISTS queue."a_{name}"')
    await admin.execute("DELETE FROM queue.queues WHERE name = $1", name)


@pytest_asyncio.fixture(scope="module", autouse=True)
async def transport_queue() -> AsyncIterator[None]:
    """Create the dedicated queue once; drop it and its registry row after."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await job_queue.create_queue(admin, QUEUE)
        yield
    finally:
        # Tables and the registry row must go: 007 asserts exactly the
        # four platform queues, so no trace may survive the suite.
        await _drop_queue(admin, QUEUE)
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
        msg_id = await job_queue.send(worker_conn, QUEUE, body, delay_seconds=delay)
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
            await job_queue.delete(self._admin, QUEUE, msg_id)


@pytest_asyncio.fixture
async def seed(admin: asyncpg.Connection) -> AsyncIterator[ProbeSeed]:
    state = ProbeSeed(admin, f"tq-{uuid.uuid4().hex[:12]}")
    try:
        yield state
    finally:
        await state.cleanup()


def _body(row: QueueMessage | asyncpg.Record) -> dict[str, Any]:
    message = row.message if isinstance(row, QueueMessage) else row["message"]
    assert isinstance(message, str)
    body: dict[str, Any] = json.loads(message)
    return body


async def _read_mine(
    worker_conn: asyncpg.Connection, marker: str, *, vt: int = 60
) -> list[QueueMessage]:
    rows = await job_queue.read(worker_conn, QUEUE, vt=vt, qty=50)
    return [row for row in rows if _body(row).get("t") == marker]


async def test_send_read_roundtrip(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    msg_id = await seed.send(worker, {"hello": "world"})

    rows = await _read_mine(worker, seed.marker)

    assert [row.msg_id for row in rows] == [msg_id]
    assert rows[0].read_ct == 1
    assert rows[0].vt > datetime.now(UTC)
    assert _body(rows[0]) == {"t": seed.marker, "payload": {"hello": "world"}}


async def test_read_claims_oldest_first(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    sent = [await seed.send(worker, {"n": n}) for n in range(3)]

    rows = await _read_mine(worker, seed.marker)

    assert [row.msg_id for row in rows] == sent


async def test_visibility_timeout_redelivers(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    msg_id = await seed.send(worker)

    first = await job_queue.read(worker, QUEUE, vt=1, qty=50)
    assert msg_id in [row.msg_id for row in first]

    assert await _read_mine(worker, seed.marker) == []

    await asyncio.sleep(1.2)
    again = await _read_mine(worker, seed.marker)
    assert [(row.msg_id, row.read_ct) for row in again] == [(msg_id, 2)]


async def test_delayed_send_stays_invisible(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    msg_id = await seed.send(worker, delay=120)

    assert await _read_mine(worker, seed.marker) == []
    assert await seed.queued_vt(msg_id) > datetime.now(UTC)

    assert await job_queue.delete(worker, QUEUE, msg_id) is True
    assert await job_queue.delete(worker, QUEUE, msg_id) is False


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
            held = await job_queue.read(first, QUEUE, vt=60, qty=3)
            assert len(held) == 3
            peer_rows = await job_queue.read(second, QUEUE, vt=0, qty=50)
            assert sorted(row.msg_id for row in peer_rows) == sorted(
                set(sent) - {row.msg_id for row in held}
            )
        finally:
            await tx.rollback()

        # Disjoint and complete: concurrent readers split everything.
        first_rows, second_rows = await asyncio.gather(
            _read_mine(first, seed.marker),
            _read_mine(second, seed.marker),
        )
        got = [row.msg_id for row in (*first_rows, *second_rows)]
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

    assert await job_queue.archive(worker, QUEUE, msg_id) is True
    assert (
        await admin.fetchval(f"SELECT count(*) FROM queue.q_{QUEUE} WHERE msg_id = $1", msg_id) == 0  # noqa: S608 QUEUE is a module constant, not user input
    )
    archived = await admin.fetchrow(
        f"SELECT msg_id, read_ct, message FROM queue.a_{QUEUE} WHERE msg_id = $1",  # noqa: S608 QUEUE is a module constant, not user input
        msg_id,
    )
    assert archived is not None
    assert _body(archived) == {"t": seed.marker, "payload": {"k": "v"}}
    assert await job_queue.archive(worker, QUEUE, msg_id) is False
    await admin.execute(f"DELETE FROM queue.a_{QUEUE} WHERE msg_id = $1", msg_id)  # noqa: S608 QUEUE is a module constant, not user input


async def test_pop_takes_oldest_and_reports_empty(
    worker: asyncpg.Connection, admin: asyncpg.Connection, seed: ProbeSeed
) -> None:
    await seed.send(worker, {"n": 1})
    await seed.send(worker, {"n": 2})

    popped = await job_queue.pop(admin, QUEUE)
    assert popped is not None
    assert _body(popped)["payload"] == {"n": 1}
    assert popped.read_ct == 0  # no lease, no read count: the row is gone
    assert await job_queue.pop(admin, QUEUE) is not None
    assert await job_queue.pop(admin, QUEUE) is None


async def test_pop_skips_invisible_messages(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    await seed.send(worker, delay=120)

    assert await job_queue.pop(worker, QUEUE) is None


async def test_concurrent_consumers_never_share_a_message(seed: ProbeSeed) -> None:
    """Four consumers on their own connections: every message is delivered once."""
    connections = [await asyncpg.connect(WORKER_DSN) for _ in range(4)]
    try:
        sent = [await seed.send(connections[0], {"n": n}) for n in range(40)]

        async def consume(connection: asyncpg.Connection) -> list[int]:
            got: list[int] = []
            while True:
                async with connection.transaction():
                    rows = await job_queue.read(connection, QUEUE, vt=60, qty=3)
                mine = [row.msg_id for row in rows if _body(row).get("t") == seed.marker]
                if not rows:
                    return got
                got.extend(mine)

        results = await asyncio.gather(*(consume(connection) for connection in connections))
        delivered = [msg_id for batch in results for msg_id in batch]
        assert sorted(delivered) == sorted(sent)
        assert len(delivered) == len(set(delivered))
    finally:
        for connection in connections:
            await connection.close()


async def test_rolled_back_claim_replays_the_message(
    worker: asyncpg.Connection, seed: ProbeSeed
) -> None:
    """A crash between read and archive replays the message.

    The claim rolls back: the message is visible again and ``read_ct``
    counts only the replayed read.
    """
    msg_id = await seed.send(worker)

    transaction = worker.transaction()
    await transaction.start()
    claimed = await _read_mine(worker, seed.marker)
    assert [row.msg_id for row in claimed] == [msg_id]
    await transaction.rollback()

    again = await _read_mine(worker, seed.marker)
    assert [(row.msg_id, row.read_ct) for row in again] == [(msg_id, 1)]


async def test_lease_runs_on_the_wall_clock(worker: asyncpg.Connection, seed: ProbeSeed) -> None:
    """Inside a long transaction the lease runs from ``clock_timestamp()``, not its start."""
    msg_id = await seed.send(worker)
    async with worker.transaction():
        await asyncio.sleep(1.1)
        claimed = await _read_mine(worker, seed.marker, vt=0)
        assert [row.msg_id for row in claimed] == [msg_id]
        start = await worker.fetchval("SELECT now()")
        assert claimed[0].vt > start


async def test_negative_delay_is_visible_at_once(
    worker: asyncpg.Connection, seed: ProbeSeed
) -> None:
    msg_id = await seed.send(worker, delay=-30)

    assert [row.msg_id for row in await _read_mine(worker, seed.marker)] == [msg_id]


async def test_unknown_queue_rejected(
    worker: asyncpg.Connection, admin: asyncpg.Connection
) -> None:
    for call in (
        job_queue.send(worker, "no_such_queue", {}),
        job_queue.read(worker, "no_such_queue", vt=60, qty=10),
        job_queue.archive(worker, "no_such_queue", 1),
        job_queue.delete(worker, "no_such_queue", 1),
        job_queue.pop(admin, "no_such_queue"),
    ):
        with pytest.raises(QueueError, match="unknown queue"):
            await call


async def test_name_rule_and_read_arguments(
    worker: asyncpg.Connection, admin: asyncpg.Connection
) -> None:
    assert job_queue.valid_queue_name("default")
    assert job_queue.valid_queue_name("b" * 47)
    for bad in ("not a queue!", "a" * 48, "1starts_with_digit", "", "x;drop"):
        assert not job_queue.valid_queue_name(bad)
        with pytest.raises(QueueError, match="invalid queue name"):
            await job_queue.create_queue(admin, bad)
        with pytest.raises(QueueError, match="invalid queue name"):
            await job_queue.send(worker, bad, {})
    with pytest.raises(QueueError, match="qty must be positive"):
        await job_queue.read(worker, QUEUE, vt=60, qty=0)
    with pytest.raises(QueueError, match="must not be negative"):
        await job_queue.read(worker, QUEUE, vt=-1, qty=10)


async def test_create_queue_is_idempotent_and_accepts_47_characters(
    admin: asyncpg.Connection, worker: asyncpg.Connection
) -> None:
    name = "b" * 47
    try:
        await job_queue.create_queue(admin, name)
        msg_id = await job_queue.send(admin, name, {"k": 1})
        await job_queue.create_queue(admin, name)  # re-running keeps the message
        assert await admin.fetchval("SELECT count(*) FROM queue.queues WHERE name = $1", name) == 1
        popped = await job_queue.pop(admin, name)
        assert popped is not None
        assert popped.msg_id == msg_id
        # A registered name whose tables went missing gets them back.
        await admin.execute(f'DROP TABLE queue."q_{name}"')
        await job_queue.create_queue(admin, name)
        assert await job_queue.pop(admin, name) is None
    finally:
        await _drop_queue(admin, name)


async def test_component_edges(
    worker: asyncpg.Connection, engine: asyncpg.Connection, seed: ProbeSeed
) -> None:
    """The engine only sends, to its declared queues; only the owner creates queues (#362)."""
    await seed.send(worker)
    (claimed,) = await _read_mine(worker, seed.marker)
    with acting_as(Component.ENGINE):
        msg_id = await job_queue.send(engine, "default", {"t": seed.marker})
        with pytest.raises(ComponentAccessError):
            await job_queue.send(engine, "events", {"t": seed.marker})
        with pytest.raises(ComponentAccessError):
            await job_queue.read(engine, "default", vt=60, qty=10)
        with pytest.raises(ComponentAccessError):
            await job_queue.release(engine, "default", [])
        with pytest.raises(ComponentAccessError):
            await job_queue.extend(engine, "default", claimed, vt=60)
    with acting_as(Component.WORKER):
        assert await job_queue.delete(worker, "default", msg_id) is True
        with pytest.raises(ComponentAccessError):
            await job_queue.create_queue(worker, "tq_nope")


async def test_release_hands_back_only_the_named_claims(
    worker: asyncpg.Connection, seed: ProbeSeed
) -> None:
    kept_id = await seed.send(worker, {"n": "kept"})
    released_id = await seed.send(worker, {"n": "released"})
    kept, released = await _read_mine(worker, seed.marker)

    with acting_as(Component.WORKER):
        assert await job_queue.release(worker, QUEUE, [released]) == 1

    # Visible at once, with the claim still counted in read_ct.
    again = await _read_mine(worker, seed.marker)
    assert [(row.msg_id, row.read_ct) for row in again] == [(released_id, 2)]
    assert kept.msg_id == kept_id


async def test_release_leaves_a_message_claimed_again_alone(
    worker: asyncpg.Connection, seed: ProbeSeed
) -> None:
    """A lease that ran out and was taken by somebody else is no longer ours to give up."""
    msg_id = await seed.send(worker)
    (stale,) = await _read_mine(worker, seed.marker, vt=0)
    (current,) = await _read_mine(worker, seed.marker)

    assert await job_queue.release(worker, QUEUE, [stale]) == 0
    assert await seed.queued_vt(msg_id) == current.vt
    assert await job_queue.release(worker, QUEUE, [current]) == 1


async def test_extend_renews_a_claim_that_still_holds(
    worker: asyncpg.Connection, seed: ProbeSeed
) -> None:
    msg_id = await seed.send(worker)
    (claim,) = await _read_mine(worker, seed.marker, vt=0)  # already run out, but not taken

    with acting_as(Component.WORKER):
        assert await job_queue.extend(worker, QUEUE, claim, vt=60)

    assert await seed.queued_vt(msg_id) > claim.vt
    assert await _read_mine(worker, seed.marker) == []


async def test_extend_reports_a_claim_that_is_lost(
    worker: asyncpg.Connection, seed: ProbeSeed
) -> None:
    msg_id = await seed.send(worker)
    (stale,) = await _read_mine(worker, seed.marker, vt=0)
    (current,) = await _read_mine(worker, seed.marker)

    assert not await job_queue.extend(worker, QUEUE, stale, vt=3600)
    assert await seed.queued_vt(msg_id) == current.vt
    await job_queue.archive(worker, QUEUE, msg_id)
    assert not await job_queue.extend(worker, QUEUE, current, vt=60)
