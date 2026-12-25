"""SIGTERM and SIGINT against a real worker process (issue #396).

Each test starts ``erp_worker.main`` in a subprocess with private queues and a
probe job, and synchronises on its log lines and on database rows. The probe
writes one row in the job transaction, so the row shows whether that
transaction committed.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import queue as job_queue
from erp_worker.runner import enqueue_job

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals only"),
]

#: Generous: a loaded CI runner starts an interpreter slowly.
STARTUP_SECONDS = 60
#: Far below the grace period of the tests that must not depend on it.
EXIT_SECONDS = 15
LONG_GRACE = 60
SHORT_GRACE = 0.5

WORKER_PROGRAM = """
import asyncio, contextlib, functools, logging, os, sys, time, uuid
from pathlib import Path

from erp_core.data import NOW, Table, insert
from erp_core.jobs import ScheduleRegistry, job
from erp_worker import main

logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
# The database is shared: no module handlers, no schedules, and a dispatcher
# scoped to a tenant that has no outbox rows.
main.discover_modules = dict
main.get_schedules = ScheduleRegistry
main.run_forever = functools.partial(main.run_forever, tenant_ids=[uuid.uuid4()])
EFFECTS = Table("events.schedule_state", columns=("last_enqueued_at",), key=("schedule",))
close_sidecar_client = main.close_sidecar_client


async def close_and_report():
    await close_sidecar_client()
    logging.info("sidecar client closed")


main.close_sidecar_client = close_and_report


@job(name="shutdown_probe", retries=0)
async def probe(ctx, mode, tag):
    row = {"schedule": tag, "last_enqueued_at": NOW}
    await insert(ctx.connection, EFFECTS, row, tenant_id=ctx.tenant_id)
    logging.info("probe running: %s", tag)
    if mode == "gate":
        while not Path(os.environ["PROBE_GATE"]).exists():
            await asyncio.sleep(0.01)
    elif mode == "sleep":
        await asyncio.sleep(600)
    elif mode == "swallow":
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(600)
    elif mode == "raise":
        try:
            await asyncio.sleep(600)
        finally:
            raise RuntimeError("failed on the way out")
    elif mode == "thread":
        await asyncio.to_thread(time.sleep, 600)


main.main()
"""


class WorkerProcess:
    """One worker subprocess and everything it has logged."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.output: list[str] = []
        self._grew = asyncio.Event()
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        assert self.process.stderr is not None
        async for line in self.process.stderr:
            self.output.append(line.decode(errors="replace"))
            self._grew.set()

    @property
    def log(self) -> str:
        return "".join(self.output)

    async def logged(self, *texts: str) -> None:
        """Wait until every one of ``texts`` has been logged."""
        try:
            async with asyncio.timeout(STARTUP_SECONDS):
                while not all(text in self.log for text in texts):
                    assert not self._reader.done(), f"worker ended early:\n{self.log}"
                    self._grew.clear()
                    await asyncio.wait(
                        [asyncio.create_task(self._grew.wait()), self._reader],
                        return_when=asyncio.FIRST_COMPLETED,
                    )
        except TimeoutError:
            pytest.fail(f"worker never logged {texts}:\n{self.log}")

    def send(self, sig: signal.Signals) -> None:
        self.process.send_signal(sig)

    async def exit_code(self) -> int:
        try:
            code = await asyncio.wait_for(self.process.wait(), timeout=EXIT_SECONDS)
        except TimeoutError:
            pytest.fail(f"worker still running {EXIT_SECONDS}s on:\n{self.log}")
        await self._reader
        return code

    async def close(self) -> None:
        if self.process.returncode is None:
            self.process.kill()
            await self.process.wait()
        await self._reader


class Probes:
    """The private queues, tenant and rows of one test."""

    def __init__(self, admin: asyncpg.Connection) -> None:
        self.admin = admin
        self.tenant_id: UUID = uuid.uuid4()
        self.queues: list[str] = []

    async def queue(self) -> str:
        name = f"t396_{uuid.uuid4().hex[:12]}"
        await job_queue.create_queue(self.admin, name)
        self.queues.append(name)
        return name

    async def send(self, queue: str, mode: str, tag: str) -> int:
        return await enqueue_job(
            self.admin,
            queue=queue,
            handler="shutdown_probe",
            tenant_id=self.tenant_id,
            payload={"kwargs": {"mode": mode, "tag": tag}},
            event_id=uuid.uuid4(),
        )

    async def committed(self) -> list[str]:
        """Tags whose job transaction committed."""
        rows = await self.admin.fetch(
            "SELECT schedule FROM events.schedule_state WHERE tenant_id = $1 ORDER BY schedule",
            self.tenant_id,
        )
        return [row["schedule"] for row in rows]

    async def waiting(self, queue: str) -> list[tuple[int, int, int]]:
        """``(msg_id, read_ct, attempts)`` of the messages still queued."""
        rows = await self.admin.fetch(
            f"SELECT msg_id, read_ct, message FROM queue.q_{queue} ORDER BY msg_id"  # noqa: S608
        )
        return [
            (row["msg_id"], row["read_ct"], json.loads(row["message"])["attempts"]) for row in rows
        ]

    async def archived(self, queue: str) -> list[int]:
        rows = await self.admin.fetch(f"SELECT msg_id FROM queue.a_{queue}")  # noqa: S608
        return [row["msg_id"] for row in rows]

    async def assert_kept_for_retry(self, queue: str, msg_id: int) -> None:
        """Claimed once, not archived, not counted as a failure, nothing committed."""
        assert await self.waiting(queue) == [(msg_id, 1, 0)]
        assert await self.archived(queue) == []
        assert await self.committed() == []
        for table in ("events.dead_letters", "events.handler_deliveries"):
            count = await self.admin.fetchval(
                f"SELECT count(*) FROM {table} WHERE tenant_id = $1",  # noqa: S608
                self.tenant_id,
            )
            assert count == 0, table
        # Visible again when the lease runs out, so it is retried.
        assert await self.admin.fetchval(
            f"SELECT vt <= clock_timestamp() + interval '60 seconds' FROM queue.q_{queue}"  # noqa: S608
        )

    async def cleanup(self) -> None:
        for table in ("events.schedule_state", "events.handler_deliveries", "events.dead_letters"):
            await self.admin.execute(
                f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608
                self.tenant_id,
            )
        for name in self.queues:
            await self.admin.execute(f"DROP TABLE queue.q_{name}, queue.a_{name}")
            await self.admin.execute("DELETE FROM queue.queues WHERE name = $1", name)


@pytest_asyncio.fixture
async def probes() -> AsyncIterator[Probes]:
    admin = await asyncpg.connect(os.environ["DATABASE_URL"])
    state = Probes(admin)
    try:
        yield state
    finally:
        await state.cleanup()
        await admin.close()


StartWorker = Callable[[list[str], float], Awaitable[WorkerProcess]]


@pytest_asyncio.fixture
async def start_worker(tmp_path: Path) -> AsyncIterator[StartWorker]:
    """Start a worker on ``queues`` with a grace period; returns once all loops run."""
    program = tmp_path / "worker.py"
    program.write_text(WORKER_PROGRAM, encoding="utf-8")
    started: list[WorkerProcess] = []

    async def start(queues: list[str], grace: float) -> WorkerProcess:
        env = {
            **os.environ,
            "WORKER_QUEUES": json.dumps(queues),
            "WORKER_SHUTDOWN_GRACE_SECONDS": str(grace),
            # Longer than any test: an idle loop must be woken, not waited out.
            "WORKER_POLL_INTERVAL_SECONDS": "300",
            "WORKER_SCHEDULE_INTERVAL_SECONDS": "3600",
            "WORKER_VISIBILITY_TIMEOUT_SECONDS": "60",
            "PROBE_GATE": str(tmp_path / "gate"),
        }
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(program), env=env, stderr=asyncio.subprocess.PIPE
        )
        worker = WorkerProcess(process)
        started.append(worker)
        await worker.logged("outbox dispatcher started", "job runner started", "scheduler started")
        return worker

    try:
        yield start
    finally:
        for worker in started:
            await worker.close()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
async def test_an_idle_worker_exits_at_once(
    probes: Probes, start_worker: StartWorker, sig: signal.Signals
) -> None:
    worker = await start_worker([await probes.queue()], LONG_GRACE)

    worker.send(sig)

    assert await worker.exit_code() == 0, worker.log
    # Every loop saw the stop event itself: none had to be cancelled.
    assert "cancelling" not in worker.log
    assert "sidecar client closed" in worker.log


async def test_the_job_in_hand_finishes_and_nothing_else_starts(
    probes: Probes, start_worker: StartWorker, tmp_path: Path
) -> None:
    queue = await probes.queue()
    running = await probes.send(queue, "gate", "a")
    claimed = await probes.send(queue, "gate", "b")  # same batch as "a"
    worker = await start_worker([queue], LONG_GRACE)
    await worker.logged("probe running: a")

    worker.send(signal.SIGTERM)
    await worker.logged("SIGTERM received")
    late = await probes.send(queue, "gate", "c")
    (tmp_path / "gate").touch()

    assert await worker.exit_code() == 0, worker.log
    assert await probes.committed() == ["a"]
    assert await probes.archived(queue) == [running]
    assert await probes.waiting(queue) == [(claimed, 1, 0), (late, 0, 0)]


async def test_jobs_over_the_grace_period_are_rolled_back_and_stay_queued(
    probes: Probes, start_worker: StartWorker
) -> None:
    """Whether the handler lets the cancellation through, swallows it or replaces it."""
    sent: dict[str, int] = {}
    for mode in ("sleep", "swallow", "raise"):
        queue = await probes.queue()
        sent[queue] = await probes.send(queue, mode, mode)
    worker = await start_worker(list(sent), SHORT_GRACE)
    await worker.logged("probe running: sleep", "probe running: swallow", "probe running: raise")

    worker.send(signal.SIGTERM)

    assert await worker.exit_code() == 0, worker.log
    assert "cancelling job-runner" in worker.log
    assert "sidecar client closed" in worker.log
    assert "did not finish in time" not in worker.log
    for queue, msg_id in sent.items():
        await probes.assert_kept_for_retry(queue, msg_id)


async def test_a_thread_that_cannot_be_cancelled_does_not_hold_the_process(
    probes: Probes, start_worker: StartWorker
) -> None:
    queue = await probes.queue()
    msg_id = await probes.send(queue, "thread", "thread")
    worker = await start_worker([queue], SHORT_GRACE)
    await worker.logged("probe running: thread")

    worker.send(signal.SIGTERM)

    assert await worker.exit_code() == 0, worker.log
    assert "did not finish in time" in worker.log
    await probes.assert_kept_for_retry(queue, msg_id)


async def test_a_second_signal_cancels_without_waiting(
    probes: Probes, start_worker: StartWorker
) -> None:
    queue = await probes.queue()
    msg_id = await probes.send(queue, "sleep", "sleep")
    worker = await start_worker([queue], LONG_GRACE)
    await worker.logged("probe running: sleep")

    worker.send(signal.SIGTERM)
    await worker.logged("SIGTERM received")
    worker.send(signal.SIGINT)

    assert await worker.exit_code() == 0, worker.log
    await probes.assert_kept_for_retry(queue, msg_id)


async def test_a_crashing_loop_takes_the_worker_down(start_worker: StartWorker) -> None:
    worker = await start_worker(["t396_no_such_queue"], LONG_GRACE)

    assert await worker.exit_code() == 1, worker.log
    assert "unknown queue" in worker.log
