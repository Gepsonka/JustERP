"""A worker whose event loop is blocked ends, and the attempt counts (issue #487).

Each test starts ``erp_worker.main`` in a subprocess, because the watchdog ends
the process.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import queue as job_queue
from erp_core.testing.database_proxy import DatabaseProxy, database_proxy
from erp_worker.stall import Watchdog

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
PATIENCE = 60

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX processes only"),
]

WORKER_PROGRAM = """
import asyncio, functools, logging, os, re, time, uuid
from pathlib import Path

from erp_core.events import get_event_handlers, on_event
from erp_core.jobs import ScheduleRegistry, job
from erp_worker import main, stall

main.discover_modules = dict
main.get_schedules = ScheduleRegistry
main.run_forever = functools.partial(main.run_forever, tenant_ids=[uuid.uuid4()])
run_forever_runner = main.run_forever_runner


def with_the_handlers_below(settings, *, handlers, **others):
    return run_forever_runner(settings, handlers=get_event_handlers(), **others)


main.run_forever_runner = with_the_handlers_below
main.Watchdog = functools.partial(stall.Watchdog, seconds=2)


async def block(ctx, how):
    logging.info("blocking")
    if how == "sleep":
        time.sleep(600)
    elif how == "in a task of its own":
        await asyncio.create_task(block(ctx, "sleep"))
    elif how == "regular expression":
        re.match(r"(a+)+$", "a" * 60 + "b")
    elif how == "calls":
        connection = ctx.connection.unscoped
        Path(os.environ["PROBE_RUNNING"]).touch()
        while True:
            try:
                await connection.fetchval("SELECT 1")
            except Exception:
                pass


@job(name="t487.block", retries=1, base_delay_seconds=0)
async def blocking(ctx, how):
    await block(ctx, how)


@on_event("t.Block", retries=1)
async def blocking_handler(event, ctx):
    await block(ctx, "sleep")


@on_event("t.Block")
async def next_handler(event, ctx):
    logging.info("the next handler ran")


main.main()
"""


class Stage:
    """A queue, a tenant, and workers that somebody starts again."""

    def __init__(self, admin: asyncpg.Connection, proxy: DatabaseProxy, folder: Path) -> None:
        self.admin = admin
        self.proxy = proxy
        self.queue = f"t487_{uuid.uuid4().hex[:12]}"
        self.tenant_id: UUID = uuid.uuid4()
        self.running = folder / "running"
        self._program = folder / "worker.py"
        self._program.write_text(WORKER_PROGRAM, encoding="utf-8")
        self._workers: list[asyncio.subprocess.Process] = []

    async def start(self) -> asyncio.subprocess.Process:
        environment = {
            **os.environ,
            "DATABASE_URL": self.proxy.dsn,
            "WORKER_QUEUES": json.dumps([self.queue]),
            "PROBE_RUNNING": str(self.running),
        }
        worker = await asyncio.create_subprocess_exec(
            sys.executable, str(self._program), env=environment, stderr=asyncio.subprocess.PIPE
        )
        self._workers.append(worker)
        return worker

    async def end_of(self, worker: asyncio.subprocess.Process) -> tuple[int | None, str]:
        """The exit code and the log of a worker that ends by itself."""
        reading = asyncio.create_task(worker.communicate())
        await asyncio.wait({reading}, timeout=PATIENCE)
        if not reading.done():
            worker.kill()
            pytest.fail(f"the worker did not end:\n{(await reading)[1].decode()}")
        return worker.returncode, reading.result()[1].decode()

    async def send(self, **body: Any) -> None:
        body = {"tenant_id": str(self.tenant_id), **body}
        await job_queue.send(self.admin, self.queue, body)

    async def send_job(self, how: str, *, attempts: int = 0) -> None:
        payload = {"kwargs": {"how": how}}
        await self.send(handler="t487.block", payload=payload, attempts=attempts)

    async def messages(self) -> list[dict[str, Any]]:
        rows = await self.admin.fetch(f"SELECT message FROM queue.q_{self.queue}")  # noqa: S608
        return [json.loads(row["message"]) for row in rows]

    async def skip_the_pauses(self) -> None:
        await self.admin.execute(f"UPDATE queue.q_{self.queue} SET vt = clock_timestamp()")  # noqa: S608

    async def is_running(self) -> bool:
        return self.running.exists()

    async def is_empty(self) -> bool:
        return await self.messages() == []

    async def dead_letters(self) -> list[tuple[str, int, str]]:
        rows = await self.admin.fetch(
            "SELECT handler, attempts, last_error FROM events.dead_letters WHERE tenant_id = $1",
            self.tenant_id,
        )
        return [(row["handler"], row["attempts"], row["last_error"]) for row in rows]

    async def clean_up(self) -> None:
        for worker in self._workers:
            if worker.returncode is None:
                worker.kill()
                await worker.wait()
        await self.admin.execute(f"DROP TABLE queue.q_{self.queue}, queue.a_{self.queue}")
        await self.admin.execute("DELETE FROM queue.queues WHERE name = $1", self.queue)
        for table in ("events.handler_deliveries", "events.dead_letters"):
            await self.admin.execute(
                f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608
                self.tenant_id,
            )


async def _until(reached: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(PATIENCE):
        while True:
            if await reached():
                return
            await asyncio.sleep(0.05)


@pytest_asyncio.fixture
async def stage(tmp_path: Path) -> AsyncIterator[Stage]:
    admin = await asyncpg.connect(DSN)
    async with database_proxy(DSN) as proxy:
        stage = Stage(admin, proxy, tmp_path)
        await job_queue.create_queue(admin, stage.queue)
        try:
            yield stage
        finally:
            await stage.clean_up()
            await admin.close()


@pytest.mark.parametrize("how", ["sleep", "in a task of its own"])
async def test_a_job_that_blocks_the_worker_fails_and_ends_in_the_dead_letters(
    stage: Stage, how: str
) -> None:
    """Otherwise each new worker would be blocked by it again."""
    await stage.send_job(how)
    code, log = await stage.end_of(await stage.start())

    assert code == 1, log
    assert "job t487.block for tenant" in log
    assert "time.sleep(600)" in log  # where it hangs
    assert [message["attempts"] for message in await stage.messages()] == [1]
    assert await stage.dead_letters() == []

    code, log = await stage.end_of(await stage.start())

    assert code == 1, log
    assert await stage.messages() == []
    ((handler, attempts, error),) = await stage.dead_letters()
    assert (handler, attempts) == ("t487.block", 2)
    assert "blocked the worker" in error


async def test_an_event_handler_that_blocks_leaves_the_event_to_the_others(stage: Stage) -> None:
    await stage.send(event_id=str(uuid.uuid4()), event_type="t.Block", payload={})
    for _ in range(2):
        code, log = await stage.end_of(await stage.start())
        assert code == 1, log
        await stage.skip_the_pauses()
    assert len(await stage.dead_letters()) == 1

    worker = await stage.start()
    await _until(stage.is_empty)
    worker.terminate()
    code, log = await stage.end_of(worker)
    assert code == 0, log
    assert "the next handler ran" in log
    assert log.count("blocking") == 0


async def test_a_job_that_keeps_calling_a_dead_connection_ends_the_worker(stage: Stage) -> None:
    """Every call fails at once, so the loop never gets a turn, nor does the timeout."""
    await stage.send_job("calls")
    worker = await stage.start()
    await _until(stage.is_running)
    stage.proxy.cut()

    code, log = await stage.end_of(worker)

    assert code == 1, log
    assert "job t487.block for tenant" in log
    assert [message["attempts"] for message in await stage.messages()] == [1]


async def test_code_that_lets_no_thread_run_ends_the_worker_as_well(stage: Stage) -> None:
    await stage.send_job("regular expression")

    code, log = await stage.end_of(await stage.start())

    assert code == -signal.SIGVTALRM, log
    assert "in block" in log  # where it hangs


async def test_a_worker_that_was_paused_goes_on(stage: Stage) -> None:
    """A laptop that slept, or a frozen container: no job is to blame."""
    worker = await stage.start()
    await stage.send_job("not at all")
    await _until(stage.is_empty)

    worker.send_signal(signal.SIGSTOP)
    await asyncio.sleep(5)  # more than twice the limit
    worker.send_signal(signal.SIGCONT)
    await asyncio.sleep(1)
    await stage.send_job("not at all")
    await _until(stage.is_empty)
    worker.terminate()

    code, log = await stage.end_of(worker)
    assert code == 0, log


async def test_a_busy_loop_is_not_taken_for_a_blocked_one(monkeypatch: pytest.MonkeyPatch) -> None:
    ended: list[str] = []
    monkeypatch.setattr(Watchdog, "_end", lambda self: ended.append("ended"))
    with Watchdog(DSN, seconds=2).watching():
        for _ in range(4):
            time.sleep(0.8)  # noqa: ASYNC251 -- a loop that is only busy
            await asyncio.sleep(0.15)
        assert ended == []
        time.sleep(3)  # noqa: ASYNC251 -- and a blocked one
        assert ended
