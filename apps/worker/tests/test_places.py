"""Several jobs at once on the ``long`` queue, shared out fairly (issue #541).

Everything here is told by the order of events: a job waits until the test lets
it go on, so a test that needs one job to run beside another hangs, and fails,
when it does not.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import queue as job_queue
from erp_core.data import Component, acting_as
from erp_core.db import CheckedConnection
from erp_core.events import TryLaterError
from erp_core.jobs import JobRegistry, JobSpec
from erp_worker import runner
from erp_worker.places import Places
from erp_worker.runner import (
    RunnerSettings,
    consume_in_places,
    enqueue_job,
    run_forever_runner,
)

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

#: Only a hang takes this long, also on a busy machine.
PATIENCE = 60
#: Long enough for several looks at the queue: who may start would have.
A_WHILE = 3 * 1.0

BATCH, IMPORT = "test.batch", "test.import"
PRINT, FETCH = "test.print", "test.fetch"
A, B, C = (UUID(int=0x541 + number) for number in range(3))


class Office:
    """Jobs that wait for the test, and what happened to them in order."""

    def __init__(self, pool: asyncpg.Pool, queue: str) -> None:
        self.pool, self.queue = pool, queue
        self.log: list[str] = []
        self.jobs = JobRegistry()
        self._go: dict[str, asyncio.Event] = {}
        self._changed = asyncio.Condition()
        self.held: set[str] = set()
        for name, options in (
            (BATCH, {"bulk": True}),
            (IMPORT, {"bulk": True}),
            (PRINT, {}),
            (FETCH, {"bulk": True, "transaction": False}),
        ):
            self.jobs.register(JobSpec(name=name, queue=queue, **options), self._work)  # type: ignore[arg-type]

    async def _work(self, _ctx: Any, name: str) -> None:
        if name in self.held:
            await self._note(f"held {name}")
            raise TryLaterError(1)
        await self._note(f"start {name}")
        try:
            await self._event(name).wait()
        except asyncio.CancelledError:
            await self._note(f"cancelled {name}")
            raise
        await self._note(f"end {name}")

    async def _note(self, what: str) -> None:
        async with self._changed:
            self.log.append(what)
            self._changed.notify_all()

    def _event(self, name: str) -> asyncio.Event:
        return self._go.setdefault(name, asyncio.Event())

    def let_go(self, *names: str) -> None:
        """Jobs of these names end as soon as they have started."""
        for name in names:
            self._event(name).set()

    async def ask(self, tenant_id: UUID, handler: str, *names: str) -> None:
        for name in names:
            await enqueue_job(
                self.pool,
                queue=self.queue,
                handler=handler,
                tenant_id=tenant_id,
                payload={"args": [name]},
            )

    async def until(self, *entries: str) -> None:
        """Wait until all of ``entries`` are in the log."""
        async with asyncio.timeout(PATIENCE), self._changed:
            await self._changed.wait_for(lambda: set(entries) <= set(self.log))

    async def claim(self) -> tuple[UUID, int] | None:
        """What a worker claims next: whose job, and its message."""
        kinds = Places(self.jobs, self.queue, 3).kinds
        with acting_as(Component.WORKER):
            async with self.pool.acquire() as connection:
                message = await job_queue.claim_in_turn(
                    connection, self.queue, vt=3600, kinds=kinds
                )
        if message is None:
            return None
        return UUID(json.loads(message.message or "")["tenant_id"]), message.msg_id

    async def waiting(self) -> int:
        """How many messages are on the queue, running ones included."""
        count = await self.pool.fetchval(f"SELECT count(*) FROM queue.q_{self.queue}")  # noqa: S608
        return int(count)

    def started(self) -> list[str]:
        return [entry.removeprefix("start ") for entry in self.log if entry.startswith("start ")]

    @asynccontextmanager
    async def worker(
        self, *, places: int = 3, lease_seconds: int = 60
    ) -> AsyncIterator[tuple[asyncio.Task[None], asyncio.Event]]:
        """A worker on the queue; at the end it has to stop by itself."""
        stop = asyncio.Event()
        with acting_as(Component.WORKER):
            consumer = asyncio.create_task(
                consume_in_places(
                    self.pool,
                    self.pool,
                    queue=self.queue,
                    jobs=self.jobs,
                    number=places,
                    visibility_timeout_seconds=lease_seconds,
                    stop_event=stop,
                )
            )
        try:
            yield consumer, stop
            if not consumer.done():
                stop.set()
                async with asyncio.timeout(PATIENCE):
                    await consumer
        finally:
            consumer.cancel()
            with suppress(asyncio.CancelledError):
                await consumer


@pytest_asyncio.fixture
async def office() -> AsyncIterator[Office]:
    queue = f"tq_places_{uuid.uuid4().hex[:12]}"
    async with asyncpg.create_pool(
        DSN, min_size=1, max_size=12, statement_cache_size=0, connection_class=CheckedConnection
    ) as pool:
        await job_queue.create_queue(pool, queue)
        try:
            yield Office(pool, queue)
        finally:
            await pool.execute(f"DROP TABLE queue.q_{queue}, queue.a_{queue}")
            await pool.execute("DELETE FROM queue.queues WHERE name = $1", queue)
            await pool.execute("DELETE FROM queue.turns WHERE queue = $1", queue)
            await pool.execute("DELETE FROM events.dead_letters WHERE queue = $1", queue)


async def test_a_colleagues_print_is_done_while_a_batch_runs(office: Office) -> None:
    await office.ask(A, BATCH, "batch")
    async with office.worker():
        await office.until("start batch")
        await office.ask(A, PRINT, "one", "two")
        office.let_go("one", "two")
        await office.until("end one", "end two")
        assert "end batch" not in office.log
        office.let_go("batch")
        await office.until("end batch")


async def test_the_worker_shares_out_the_long_queue(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As many jobs at once as child processes, each with the connections it needs."""
    monkeypatch.setattr(runner, "LONG_QUEUE", office.queue)
    monkeypatch.setenv("CHILD_PROCESSES", "4")
    monkeypatch.setenv("WORKER_POOL_MAX_SIZE", "1")
    settings = RunnerSettings(queues=(office.queue,))
    stop = asyncio.Event()
    for tenant_id, handler, name in ((A, BATCH, "a"), (B, BATCH, "b"), (A, PRINT, "c")):
        await office.ask(tenant_id, handler, name)
    with acting_as(Component.WORKER):
        worker = asyncio.create_task(
            run_forever_runner(
                settings, jobs=office.jobs, stop_event=stop, watch=lambda _consumer: None
            )
        )
    try:
        await office.until("start a", "start b", "start c")
        await office.ask(C, PRINT, "d")
        await office.until("start d")
        office.let_go("a", "b", "c", "d")
        await office.until("end a", "end b", "end c", "end d")
    finally:
        stop.set()
        async with asyncio.timeout(PATIENCE):
            await worker


async def test_a_slow_receiver_holds_up_only_its_own_company(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker shares out ``webhooks`` too, with a fixed number of places (issue #597)."""
    monkeypatch.setattr(runner, "WEBHOOKS_QUEUE", office.queue)
    monkeypatch.setenv("CHILD_PROCESSES", "1")
    monkeypatch.setenv("WORKER_POOL_MAX_SIZE", "1")
    stop = asyncio.Event()
    await office.ask(A, PRINT, "slow", "behind it")
    await office.ask(B, PRINT, "other")
    await office.ask(C, PRINT, "third")
    with acting_as(Component.WORKER):
        worker = asyncio.create_task(
            run_forever_runner(
                RunnerSettings(queues=(office.queue,)),
                jobs=office.jobs,
                stop_event=stop,
                watch=lambda _consumer: None,
            )
        )
    try:
        await office.until("start slow", "start other")
        office.let_go("other", "third")
        await office.until("end other", "end third")
        assert "start behind it" not in office.log
        office.let_go("slow", "behind it")
        await office.until("end behind it")
    finally:
        stop.set()
        async with asyncio.timeout(PATIENCE):
            await worker


async def test_a_company_has_one_of_each_kind_running(office: Office) -> None:
    await office.ask(A, BATCH, "batch 1", "batch 2")
    await office.ask(A, PRINT, "print 1", "print 2")
    async with office.worker(places=9), office.worker(places=9):
        await office.until("start batch 1", "start print 1")
        await asyncio.sleep(A_WHILE)
        assert set(office.started()) == {"batch 1", "print 1"}
        office.let_go("batch 1")
        await office.until("start batch 2")
        assert "print 2" not in office.started()
        office.let_go("batch 2", "print 1", "print 2")
        await office.until("end print 2", "end batch 2")


@pytest.mark.parametrize(("many", "other"), [(BATCH, PRINT), (PRINT, BATCH)])
async def test_neither_kind_takes_the_last_place(office: Office, many: str, other: str) -> None:
    for tenant_id, name in ((A, "a"), (B, "b"), (C, "c")):
        await office.ask(tenant_id, many, name)
    async with office.worker(places=3):
        await office.until("start a", "start b")
        await asyncio.sleep(A_WHILE)
        assert office.started() == ["a", "b"]
        await office.ask(C, other, "other")
        office.let_go("other")
        await office.until("end other")
        assert office.started() == ["a", "b", "other"]
        office.let_go("a", "b", "c")
        await office.until("end c")


async def test_work_that_only_waits_for_a_server_needs_no_place(office: Office) -> None:
    """Fetching exchange rates is no slower for all the prints, and they are not for it."""
    await office.ask(A, BATCH, "batch")
    await office.ask(B, PRINT, "print")
    async with office.worker(places=2):
        await office.until("start batch", "start print")
        await office.ask(C, FETCH, "fetch 1")
        await office.ask(B, FETCH, "fetch 2")
        await office.until("start fetch 1")
        await asyncio.sleep(A_WHILE)
        assert "fetch 2" not in office.started()  # one at a time, as on any other queue
        office.let_go("fetch 1", "fetch 2")
        await office.until("end fetch 2")
        assert not {"end batch", "end print"} & set(office.log)
        office.let_go("batch", "print")


async def test_one_place_serves_both_kinds(office: Office) -> None:
    await office.ask(A, BATCH, "batch")
    await office.ask(A, PRINT, "print")
    office.let_go("batch", "print")
    async with office.worker(places=1):
        await office.until("end batch", "end print")
    assert office.log == ["start batch", "end batch", "start print", "end print"]


async def test_companies_take_turns_whoever_asked_for_more(office: Office) -> None:
    await office.ask(A, PRINT, "a1", "a2", "a3")
    await office.ask(B, PRINT, "b1", "b2")
    await office.ask(C, PRINT, "c1")
    office.let_go("a1", "a2", "a3", "b1", "b2", "c1")
    async with office.worker(places=1):
        await office.until("end a3")
    assert office.started() == ["a1", "b1", "c1", "a2", "b2", "a3"]


async def test_the_turn_survives_the_worker(office: Office) -> None:
    await office.ask(A, PRINT, "a1", "a2")
    await office.ask(B, PRINT, "b1")
    for name in ("a1", "b1", "a2"):
        async with office.worker(places=1) as (_, stop):
            await office.until(f"start {name}")
            stop.set()  # it finishes this one and starts no other
            office.let_go(name)
    assert office.started() == ["a1", "b1", "a2"]


async def test_nobody_gets_a_second_bulk_place_while_another_company_waits(office: Office) -> None:
    """Also when the other one's last turn was later."""
    await office.ask(A, BATCH, "a batch")
    assert await _whose(office) == A
    await office.ask(B, PRINT, "b print")  # B's last turn is later than A's
    assert await _whose(office) == B
    await office.ask(A, IMPORT, "a import")
    await office.ask(B, IMPORT, "b import")
    assert [await _whose(office), await _whose(office)] == [B, A]


@pytest.mark.parametrize("running", [BATCH, FETCH])
async def test_a_running_batch_holds_back_no_single_print_of_the_company(
    office: Office, running: str
) -> None:
    """Whoever's last turn is longest ago comes first, as if nothing else ran."""
    await office.ask(A, running, "running")
    assert await _whose(office) == A
    await office.ask(B, FETCH if running == BATCH else BATCH, "b")
    assert await _whose(office) == B
    await office.pool.execute(  # B's is done
        f"DELETE FROM queue.q_{office.queue} WHERE message->>'tenant_id' = $1",  # noqa: S608
        str(B),
    )
    await office.ask(B, PRINT, "b print")
    await office.ask(A, PRINT, "a print")
    assert [await _whose(office), await _whose(office)] == [A, B]


async def test_a_message_that_comes_later_is_not_a_running_one(office: Office) -> None:
    await enqueue_job(
        office.pool,
        queue=office.queue,
        handler=PRINT,
        tenant_id=A,
        payload={"args": ["later"]},
        delay_seconds=3600,
    )
    await office.ask(A, PRINT, "now")
    assert await _whose(office) == A


async def _whose(office: Office) -> UUID | None:
    claimed = await office.claim()
    return None if claimed is None else claimed[0]


async def test_two_workers_share_one_order(office: Office) -> None:
    """Claims come one after the other, so two at once never start a company's work twice."""
    await office.ask(A, PRINT, *(f"a{n}" for n in range(6)))
    await office.ask(B, PRINT, *(f"b{n}" for n in range(6)))
    for _ in range(6):
        claimed = await asyncio.gather(*(office.claim() for _ in range(5)))
        running = dict(claim for claim in claimed if claim is not None)
        assert sorted(running) == [A, B]
        assert claimed.count(None) == 3
        for msg_id in running.values():
            await job_queue.archive(office.pool, office.queue, msg_id)
    assert await office.claim() is None


async def test_the_work_of_a_dead_worker_is_done_by_another(office: Office) -> None:
    """Its lease blocks the company's work of that kind only, and only until it runs out."""
    await office.ask(A, PRINT, "a1", "a2")
    dead = await office.claim()
    assert dead is not None
    await office.ask(A, BATCH, "a batch")
    await office.ask(B, PRINT, "b1")
    office.let_go("a1", "a2", "a batch", "b1")
    async with office.worker():
        await office.until("end b1", "end a batch")
        assert not {"a1", "a2"} & set(office.started())
        await office.pool.execute(
            f"UPDATE queue.q_{office.queue} SET vt = clock_timestamp()"  # noqa: S608
            " WHERE msg_id = $1",
            dead[1],
        )
        await office.until("end a1", "end a2")
        assert office.started()[-2:] == ["a1", "a2"]


async def test_work_that_is_held_up_takes_no_place(office: Office) -> None:
    held = [f"held {number}" for number in range(8)]
    office.held.update(held)
    await office.ask(A, PRINT, *held)
    await office.ask(B, PRINT, "free")
    office.let_go("free", *held)
    async with office.worker(places=1):
        await office.until("end free")
        assert office.log.count("held held 0") == 1
        assert len([entry for entry in office.log if entry.startswith("held")]) <= 2
        await office.until(*(f"held {name}" for name in held))
        office.held.clear()
        await office.until(*(f"end {name}" for name in held))


async def test_stopping_lets_running_work_finish_and_starts_nothing(office: Office) -> None:
    await office.ask(A, BATCH, "batch")
    await office.ask(A, PRINT, "print")
    async with office.worker() as (consumer, stop):
        await office.until("start batch", "start print")
        stop.set()
        await office.ask(B, PRINT, "late")
        office.let_go("batch", "print", "late")
        async with asyncio.timeout(PATIENCE):
            await consumer
    assert set(office.log) == {"start batch", "start print", "end batch", "end print"}
    assert await office.waiting() == 1


async def test_cancelling_the_worker_cancels_all_its_work(office: Office) -> None:
    await office.ask(A, BATCH, "batch")
    await office.ask(B, PRINT, "print")
    async with office.worker() as (consumer, _):
        await office.until("start batch", "start print")
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer
    assert set(office.log[2:]) == {"cancelled batch", "cancelled print"}
    # Neither is done: another worker makes them once the leases have run out.
    assert await office.waiting() == 2


@pytest.mark.parametrize("body", ['{"tenant_id": "x"}', '{"handler": "nobody.knows"}'])
async def test_a_message_nobody_can_run_is_put_away(office: Office, body: str) -> None:
    await job_queue.send(office.pool, office.queue, body)
    await office.ask(A, PRINT, "print")
    office.let_go("print")
    async with office.worker(places=1):
        await office.until("end print")
    assert await office.waiting() == 0


async def test_a_job_that_breaks_the_runner_gives_its_place_back(
    office: Office, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    really: Callable[..., Any] = runner._consume_batch
    errors: list[BaseException] = [RuntimeError("bug"), asyncio.CancelledError()]

    async def broken(*args: Any, **more: Any) -> None:
        if errors:
            raise errors.pop()
        await really(*args, **more)

    monkeypatch.setattr(runner, "_consume_batch", broken)
    await office.ask(A, PRINT, "a")
    await office.ask(B, PRINT, "b")
    await office.ask(C, PRINT, "c")
    office.let_go("c")
    async with office.worker(places=1):
        await office.until("end c")
    said = " ".join(record.message for record in caplog.records)
    assert "runner bug" in said
    assert "unrequested CancelledError" in said


def _running(places: Places, handlers: Iterable[str]) -> Places:
    for handler in handlers:
        places.take(handler)
    return places


def test_jobs_of_one_kind_leave_no_place_free() -> None:
    jobs = JobRegistry()

    async def nothing() -> None: ...

    jobs.register(JobSpec(name=PRINT, queue="webhooks"), nothing)
    places = _running(Places(jobs, "webhooks", 2), [PRINT])
    assert places.without_room() == set()
    assert _running(places, [PRINT]).without_room() == {PRINT}


@pytest.mark.parametrize(
    ("number", "running", "may_not", "full"),
    [
        (3, [], set(), False),
        (3, [BATCH], set(), False),
        (3, [BATCH, BATCH], {BATCH}, False),
        (3, [PRINT, PRINT], {PRINT}, False),
        (3, [BATCH, BATCH, PRINT], {BATCH, PRINT}, False),
        (3, [BATCH, BATCH, PRINT, FETCH], {BATCH, PRINT, FETCH}, True),
        (2, [BATCH], {BATCH}, False),
        (1, [], set(), False),
        (1, [PRINT], {BATCH, PRINT}, False),
        (1, [PRINT, FETCH], {BATCH, PRINT, FETCH}, True),
    ],
)
def test_who_may_start(number: int, running: list[str], may_not: set[str], full: bool) -> None:
    jobs = JobRegistry()

    async def nothing() -> None: ...

    for spec in (
        JobSpec(name=BATCH, queue="long", bulk=True),
        JobSpec(name=PRINT, queue="long"),
        JobSpec(name=FETCH, queue="long", transaction=False),
        JobSpec(name="elsewhere", queue="default"),
    ):
        jobs.register(spec, nothing)
    places = _running(Places(jobs, "long", number), running)
    assert places.without_room() == may_not
    assert places.are_full() is full
    for handler in running:
        places.give_back(handler)
    assert places.without_room() == set()
