"""The one line on queues that hold work and that no worker takes (issue #597)."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest
import pytest_asyncio
from erp_core import queue as job_queue
from erp_core.data import Component, acting_as
from erp_core.kernel.schema.queue import KERNEL_QUEUES
from erp_worker import unserved
from erp_worker.unserved import report_unserved_queues

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

PATIENCE = 60
#: Stands for the minute after the start.
SOON = 0.2


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    async with asyncpg.create_pool(DSN, min_size=1, max_size=2, statement_cache_size=0) as pool:
        yield pool


@pytest_asyncio.fixture
async def queue(pool: asyncpg.Pool) -> AsyncIterator[str]:
    """A queue with two messages that have waited for a while."""
    name = f"tq_unserved_{uuid.uuid4().hex[:12]}"
    await job_queue.create_queue(pool, name)
    try:
        for number in range(2):
            await job_queue.send(pool, name, {"number": number})
        await pool.execute(f"UPDATE queue.q_{name} SET vt = vt - interval '1 minute'")  # noqa: S608
        yield name
    finally:
        await pool.execute(f"DROP TABLE queue.q_{name}, queue.a_{name}")
        await pool.execute("DELETE FROM queue.queues WHERE name = $1", name)


async def _report(pool: asyncpg.Pool, *served: str) -> None:
    with acting_as(Component.WORKER):
        async with asyncio.timeout(PATIENCE):
            await report_unserved_queues(
                pool,
                served=(*KERNEL_QUEUES, *served),
                stop_event=asyncio.Event(),
                after_seconds=SOON,
            )


def _lines(caplog: pytest.LogCaptureFixture, queue: str) -> list[str]:
    return [record.getMessage() for record in caplog.records if queue in record.getMessage()]


async def test_one_line_names_the_queue_and_its_work(
    pool: asyncpg.Pool, queue: str, caplog: pytest.LogCaptureFixture
) -> None:
    await _report(pool)
    (line,) = _lines(caplog, queue)
    assert f"{queue} (2 waiting)" in line
    assert "WORKER_QUEUES" in line


async def test_a_queue_of_its_own_is_not_named(
    pool: asyncpg.Pool, queue: str, caplog: pytest.LogCaptureFixture
) -> None:
    await _report(pool, queue)
    assert not _lines(caplog, queue)


@pytest.mark.parametrize("sign", ["runs one", "has ended one"])
async def test_a_queue_another_worker_takes_is_not_neglected(
    pool: asyncpg.Pool, queue: str, sign: str
) -> None:
    with acting_as(Component.WORKER):
        assert await job_queue.neglected(pool, queue, seconds=30) == 2
        (taken,) = await job_queue.read(pool, queue, vt=60, qty=1)
        if sign == "has ended one":
            await job_queue.archive(pool, queue, taken.msg_id)
        assert await job_queue.neglected(pool, queue, seconds=30) == 0


async def test_work_that_is_not_due_or_has_just_come_is_not_waiting(
    pool: asyncpg.Pool, queue: str
) -> None:
    await pool.execute(
        f"UPDATE queue.q_{queue} SET vt = clock_timestamp()"  # noqa: S608
        " + make_interval(hours => (message->>'number')::int)"
    )
    with acting_as(Component.WORKER):
        assert await job_queue.neglected(pool, queue, seconds=30) == 0


async def test_it_looks_again_when_the_database_was_away(
    pool: asyncpg.Pool,
    queue: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looks = 0
    look = unserved._waiting

    async def away_once(*args: object) -> dict[str, int]:
        nonlocal looks
        looks += 1
        if looks == 1:
            raise ConnectionRefusedError
        return await look(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(unserved, "_waiting", away_once)
    caplog.set_level(logging.INFO)
    await _report(pool)
    assert looks == 2
    assert len(_lines(caplog, queue)) == 1


async def test_a_worker_that_stops_does_not_wait_for_it(pool: asyncpg.Pool) -> None:
    stop = asyncio.Event()
    stop.set()
    async with asyncio.timeout(PATIENCE):
        await report_unserved_queues(pool, served=(), stop_event=stop, after_seconds=3600)
