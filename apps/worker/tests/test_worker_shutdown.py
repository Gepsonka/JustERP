"""SIGTERM and SIGINT against a real worker process (issue #396).

Each test starts ``erp_worker.main`` in a subprocess with private queues and a
probe job, and synchronises on its log lines and on database rows. The probe
writes one row in the job transaction, so the row shows whether that
transaction committed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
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
from erp_core.data import NOW, Table, insert
from erp_core.events import WorkerEvent
from erp_core.jobs import RetryPolicy
from erp_worker.runner import HandlerContext, enqueue_job, run_event_handler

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
#: The loops still busy are listed on one line; idle ones may still be on their way out.
JOB_RUNNER_CANCELLED = r"cancelling .*job-runner"
#: Replaces CLEANUP_SECONDS where a test waits for the forced exit anyway.
SHORT_CLEANUP = 1.0
#: The table the probe handlers write to, inside their transaction.
EFFECTS = Table("events.schedule_state", columns=("last_enqueued_at",), key=("schedule",))

WORKER_PROGRAM = """
import asyncio, contextlib, functools, logging, os, sys, time, uuid
from pathlib import Path

from erp_core.data import NOW, Table, insert
from erp_core.jobs import ScheduleRegistry, job
from erp_worker import main, runner, shutdown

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

if os.environ.get("PROBE_CLEANUP_SECONDS"):
    shutdown.CLEANUP_SECONDS = float(os.environ["PROBE_CLEANUP_SECONDS"])

if os.environ.get("PROBE_BROKEN_DISPATCHER"):

    async def broken_dispatcher(*_, stop_event, **__):
        logging.info("outbox dispatcher started")
        await stop_event.wait()
        raise RuntimeError("dispatcher broke")

    main.run_forever = broken_dispatcher


# The timeout of a job that must be inside its loop first, however slow the machine.
ON_EVENT = 599
inside = asyncio.Event()
time_out_by_the_clock = runner._time_out


async def time_out(task, seconds):
    if seconds != ON_EVENT:
        return await time_out_by_the_clock(task, seconds)
    waiting = asyncio.create_task(inside.wait())
    await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
    waiting.cancel()
    inside.clear()


# With a retry: a false failure then shows as a requeued copy with attempts=1.
@job(name="shutdown_probe", retries=1)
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
    elif mode == "ignore":
        while True:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(600)
    elif mode == "thread":
        await asyncio.to_thread(time.sleep, 600)


@job(name="abandoned_probe", retries=0, timeout=0.01)
async def abandoned(ctx):
    while True:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(600)


async def keep_calling(connection, mode):
    statement = await connection.prepare("SELECT 1")
    inside.set()
    while True:
        try:
            if mode == "statement":
                await statement.fetchval()
            elif mode == "transaction":
                async with connection.transaction():
                    await connection.execute("SELECT 1")
            else:
                await connection.fetchval("SELECT 1")
        except BaseException:
            pass


@job(name="calling_probe", retries=1, base_delay_seconds=0, timeout=ON_EVENT)
async def calling(ctx, mode):
    await keep_calling(ctx.connection, mode)


@job(
    name="calling_probe_detached",
    retries=1,
    base_delay_seconds=0,
    timeout=ON_EVENT,
    transaction=False,
)
async def calling_detached(ctx, mode):
    async with ctx.transaction() as tx:
        await keep_calling(tx.connection, mode)


runner.CANCEL_SECONDS = 0.01
runner._time_out = time_out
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

    async def exit_code(self, seconds: float = EXIT_SECONDS) -> int:
        try:
            code = await asyncio.wait_for(self.process.wait(), timeout=seconds)
        except TimeoutError:
            pytest.fail(f"worker still running {seconds}s on:\n{self.log}")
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

    async def visible(self, queue: str) -> list[int]:
        """Messages another worker could claim now."""
        rows = await self.admin.fetch(
            f"SELECT msg_id FROM queue.q_{queue} WHERE vt <= clock_timestamp() ORDER BY msg_id"  # noqa: S608
        )
        return [row["msg_id"] for row in rows]

    async def archived(self, queue: str) -> list[int]:
        rows = await self.admin.fetch(f"SELECT msg_id FROM queue.a_{queue}")  # noqa: S608
        return [row["msg_id"] for row in rows]

    async def deliveries(self) -> int:
        rows = await self.admin.fetch(
            "SELECT 1 FROM events.handler_deliveries WHERE tenant_id = $1", self.tenant_id
        )
        return len(rows)

    async def assert_kept_for_retry(
        self, queue: str, msg_id: int, *, released: tuple[int, ...] = ()
    ) -> None:
        """Claimed once, not archived, not counted as a failure, nothing committed.

        ``msg_id`` stays leased; the ``released`` ones, claimed with it but
        never started, can be claimed at once.
        """
        assert await self.waiting(queue) == [(each, 1, 0) for each in (msg_id, *released)]
        assert await self.visible(queue) == list(released)
        assert await self.archived(queue) == []
        assert await self.committed() == []
        assert await self.deliveries() == 0
        assert not await self.admin.fetchval(
            "SELECT count(*) FROM events.dead_letters WHERE tenant_id = $1", self.tenant_id
        )
        # Visible again when the lease runs out, so it is retried.
        assert await self.admin.fetchval(
            f"SELECT vt <= clock_timestamp() + interval '60 seconds' FROM queue.q_{queue}"  # noqa: S608
        )

    async def drop(self, queue: str) -> None:
        await self.admin.execute(f"DROP TABLE IF EXISTS queue.q_{queue}, queue.a_{queue}")

    async def cleanup(self) -> None:
        for table in ("events.schedule_state", "events.handler_deliveries", "events.dead_letters"):
            await self.admin.execute(
                f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608
                self.tenant_id,
            )
        for name in self.queues:
            await self.drop(name)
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


StartWorker = Callable[..., Awaitable[WorkerProcess]]


@pytest_asyncio.fixture
async def start_worker(tmp_path: Path) -> AsyncIterator[StartWorker]:
    """Start a worker on ``queues`` with a grace period.

    Returns once all loops run, unless ``ready`` is false (a worker that may
    end before that).
    """
    program = tmp_path / "worker.py"
    program.write_text(WORKER_PROGRAM, encoding="utf-8")
    started: list[WorkerProcess] = []

    async def start(
        queues: list[str],
        grace: float,
        *,
        ready: bool = True,
        broken_dispatcher: bool = False,
        cleanup: float | None = None,
    ) -> WorkerProcess:
        env = {
            **os.environ,
            "WORKER_QUEUES": json.dumps(queues),
            "WORKER_SHUTDOWN_GRACE_SECONDS": str(grace),
            # Longer than any test: an idle loop must be woken, not waited out.
            "WORKER_POLL_INTERVAL_SECONDS": "300",
            "WORKER_SCHEDULE_INTERVAL_SECONDS": "3600",
            "WORKER_VISIBILITY_TIMEOUT_SECONDS": "60",
            "PROBE_GATE": str(tmp_path / "gate"),
            "PROBE_BROKEN_DISPATCHER": "1" if broken_dispatcher else "",
            "PROBE_CLEANUP_SECONDS": "" if cleanup is None else str(cleanup),
        }
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(program), env=env, stderr=asyncio.subprocess.PIPE
        )
        worker = WorkerProcess(process)
        started.append(worker)
        if ready:
            await worker.logged(
                "outbox dispatcher started", "job runner started", "scheduler started"
            )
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
    # main() configured the log: info lines show, with level and logger.
    assert "INFO: erp_worker.dispatcher: outbox dispatcher started" in worker.log
    assert f"INFO: erp_worker.shutdown: {sig.name} received" in worker.log
    assert "INFO: erp_worker.runner: job runner stopped" in worker.log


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
    # "b" was claimed but never started: handed back, not left to its lease.
    assert await probes.visible(queue) == [claimed, late]
    assert "released 1 unstarted message(s)" in worker.log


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
    assert re.search(JOB_RUNNER_CANCELLED, worker.log), worker.log
    assert "sidecar client closed" in worker.log
    assert "did not finish in time" not in worker.log
    # A cancellation counted as a failure would requeue or dead-letter here.
    assert "runner bug" not in worker.log
    for queue, msg_id in sent.items():
        await probes.assert_kept_for_retry(queue, msg_id)


@pytest.mark.parametrize(
    ("grace", "signals"),
    [
        (SHORT_GRACE, [signal.SIGTERM]),
        # A second signal brings the forced exit forward too.
        (LONG_GRACE, [signal.SIGTERM, signal.SIGTERM]),
    ],
    ids=["grace-over", "second-signal"],
)
async def test_a_thread_that_cannot_be_cancelled_does_not_hold_the_process(
    probes: Probes, start_worker: StartWorker, grace: float, signals: list[signal.Signals]
) -> None:
    queue = await probes.queue()
    msg_id = await probes.send(queue, "thread", "thread")
    worker = await start_worker([queue], grace, cleanup=SHORT_CLEANUP)
    await worker.logged("probe running: thread")

    for sig in signals:
        worker.send(sig)
        await worker.logged(f"{sig.name} received")

    assert await worker.exit_code() == 0, worker.log
    assert "did not finish in time" in worker.log
    await probes.assert_kept_for_retry(queue, msg_id)


async def test_an_abandoned_handler_does_not_use_up_the_grace_period(
    probes: Probes, start_worker: StartWorker
) -> None:
    queue = await probes.queue()
    await enqueue_job(
        probes.admin, queue=queue, handler="abandoned_probe", tenant_id=probes.tenant_id
    )
    worker = await start_worker([queue], LONG_GRACE, cleanup=SHORT_CLEANUP)
    await worker.logged("ignored the cancellation at its timeout")

    worker.send(signal.SIGTERM)

    assert await worker.exit_code() == 0, worker.log


@pytest.mark.parametrize(
    ("handler", "mode"),
    [
        ("calling_probe", "query"),
        ("calling_probe", "transaction"),
        ("calling_probe", "statement"),
        ("calling_probe_detached", "query"),
    ],
)
async def test_an_abandoned_handler_that_keeps_calling_does_not_freeze_the_worker(
    probes: Probes, start_worker: StartWorker, handler: str, mode: str
) -> None:
    """It swallows every error, so refusing it at once would never yield."""
    bad, good = await probes.queue(), await probes.queue()
    await enqueue_job(
        probes.admin,
        queue=bad,
        handler=handler,
        tenant_id=probes.tenant_id,
        payload={"kwargs": {"mode": mode}},
    )
    worker = await start_worker([bad, good], LONG_GRACE, cleanup=SHORT_CLEANUP)

    async def letters() -> list[int]:
        rows = await probes.admin.fetch(
            "SELECT attempts FROM events.dead_letters WHERE tenant_id = $1", probes.tenant_id
        )
        return [row["attempts"] for row in rows]

    async with asyncio.timeout(STARTUP_SECONDS):
        while not await letters():  # noqa: ASYNC110 state of Postgres, no event to wait for
            await asyncio.sleep(0.05)
    assert await letters() == [2]
    assert worker.log.count("ignored the cancellation at its timeout") == 2
    # Both runs go on calling, and the other queue still works.
    msg_id = await probes.send(good, "quick", "quick")
    async with asyncio.timeout(STARTUP_SECONDS):
        while await probes.archived(good) != [msg_id]:  # noqa: ASYNC110 state of Postgres
            await asyncio.sleep(0.05)
    assert await probes.committed() == ["quick"]
    assert "has ended" not in worker.log

    worker.send(signal.SIGTERM)

    assert await worker.exit_code() == 0, worker.log


async def test_a_second_signal_cancels_without_waiting(
    probes: Probes, start_worker: StartWorker
) -> None:
    queue = await probes.queue()
    msg_id = await probes.send(queue, "sleep", "sleep")
    unstarted = await probes.send(queue, "sleep", "unstarted")  # same batch
    worker = await start_worker([queue], LONG_GRACE)
    await worker.logged("probe running: sleep")

    worker.send(signal.SIGTERM)
    await worker.logged("SIGTERM received")
    worker.send(signal.SIGINT)

    assert await worker.exit_code() == 0, worker.log
    # Cancelled cleanly, not merely killed by the forced exit a moment later.
    assert re.search(JOB_RUNNER_CANCELLED, worker.log), worker.log
    assert "did not finish in time" not in worker.log
    # A shutdown's cancellation is not reported as a failing job.
    assert f"for tenant {probes.tenant_id} failed" not in worker.log
    # The cancelled job keeps its lease; the one behind it does not.
    await probes.assert_kept_for_retry(queue, msg_id, released=(unstarted,))


@pytest.mark.parametrize("mode", ["pass", "swallow", "raise"])
async def test_a_cancelled_event_handler_neither_commits_nor_fails(
    probes: Probes, mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    started = asyncio.Event()

    async def handler(event: WorkerEvent, ctx: HandlerContext) -> None:
        row = {"schedule": mode, "last_enqueued_at": NOW}
        await insert(ctx.connection, EFFECTS, row, tenant_id=ctx.tenant_id)
        started.set()
        if mode == "pass":
            await asyncio.sleep(600)
        elif mode == "swallow":
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(600)
        else:
            try:
                await asyncio.sleep(600)
            finally:
                raise RuntimeError("failed on the way out")

    event = WorkerEvent(
        event_id=uuid.uuid4(),
        tenant_id=probes.tenant_id,
        event_type="t396.Probe.created",
        entity_key=None,
        document_id=None,
        payload={},
        attempts=0,
    )
    async with asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=1) as pool:
        attempt = asyncio.create_task(
            run_event_handler(
                pool,
                handler_name="t396.handler",
                fn=handler,
                event=event,
                policy=RetryPolicy(max_attempts=3),
                timeout_seconds=600,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=EXIT_SECONDS)
        attempt.cancel()
        # No outcome at all: nothing for the caller to archive or requeue.
        with pytest.raises(asyncio.CancelledError):
            await attempt

    assert await probes.committed() == []
    assert await probes.deliveries() == 0
    if mode == "pass":
        assert f"for event {event.event_id} failed" not in caplog.text


async def test_a_crash_during_the_drain_is_reported_past_a_stuck_handler(
    probes: Probes, start_worker: StartWorker
) -> None:
    queue = await probes.queue()
    msg_id = await probes.send(queue, "ignore", "ignore")
    worker = await start_worker([queue], SHORT_GRACE, broken_dispatcher=True, cleanup=SHORT_CLEANUP)
    await worker.logged("probe running: ignore")

    worker.send(signal.SIGTERM)

    assert await worker.exit_code() == 1, worker.log
    assert "outbox-dispatcher crashed" in worker.log
    assert "RuntimeError: dispatcher broke" in worker.log
    await probes.assert_kept_for_retry(queue, msg_id)


async def test_a_crashed_consumer_ends_the_worker_past_a_stuck_handler(
    probes: Probes, start_worker: StartWorker
) -> None:
    """No signal: the stuck handler would otherwise keep the worker up for ever."""
    queue, doomed = await probes.queue(), await probes.queue()
    msg_id = await probes.send(queue, "ignore", "ignore")
    worker = await start_worker([queue, doomed], LONG_GRACE, cleanup=SHORT_CLEANUP)
    await worker.logged("probe running: ignore")

    await probes.drop(doomed)

    assert await worker.exit_code() == 1, worker.log
    assert f"consumer-{doomed} crashed" in worker.log
    assert "unknown queue" in worker.log
    await probes.assert_kept_for_retry(queue, msg_id)


async def test_a_crashing_loop_takes_the_worker_down(start_worker: StartWorker) -> None:
    # Not waiting for the loops: the crash may come before they all start.
    worker = await start_worker(["t396_no_such_queue"], LONG_GRACE, ready=False)

    assert await worker.exit_code(STARTUP_SECONDS + EXIT_SECONDS) == 1, worker.log
    assert "unknown queue" in worker.log
