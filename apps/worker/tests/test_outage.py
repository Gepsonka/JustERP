"""The worker rides out a database that is away (issue #487).

The loops reach the test database through a proxy of the test, which plays the
restart, the broken network and the server without room. The server itself is
shared and never touched.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import queue as job_queue
from erp_core.data import Component, acting_as
from erp_core.data.writes import raw_write
from erp_core.db import CheckedConnection, NoFreeConnectionError, engine_transaction_for_job
from erp_core.events import EventHandlerRegistry, EventHandlerSpec, WorkerEvent
from erp_core.jobs import JobRegistry, ScheduleRegistry, job
from erp_core.metadata import indexes
from erp_core.metadata.indexes import ensure_list_index, index_is_usable
from erp_core.queue import enqueue_job
from erp_core.testing.database_proxy import DatabaseProxy, database_proxy
from erp_core.testing.schema import create_entity_table
from erp_worker import database as outage
from erp_worker import runner
from erp_worker.database import Database, DatabaseAwayError, is_away, pauses, was_cut_off
from erp_worker.dispatcher import DispatcherSettings, run_forever
from erp_worker.health import answering
from erp_worker.indexes import run_forever_index_builder
from erp_worker.runner import RunnerSettings, run_forever_runner
from erp_worker.scheduler import SchedulerSettings, run_forever_scheduler
from erp_worker.stored_answers import run_forever_cleanup
from pydantic import SecretStr

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
#: Only a hang takes this long, also on a busy machine.
PATIENCE = 60

pytestmark = pytest.mark.db


async def _until(reached: Callable[[], bool | Awaitable[bool]]) -> None:
    async with asyncio.timeout(PATIENCE):
        while True:
            answer = reached()
            if answer if isinstance(answer, bool) else await answer:
                return
            await asyncio.sleep(0.02)


async def _ask(port: int, path: str) -> tuple[int, dict[str, Any]]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: worker\r\n\r\n".encode())
    head, _, body = (await reader.read()).partition(b"\r\n\r\n")
    writer.close()
    return int(head.split()[1]), json.loads(body)


class World:
    """A private queue, a tenant, and a whole worker behind the proxy."""

    def __init__(self, admin: asyncpg.Connection, proxy: DatabaseProxy, queue: str) -> None:
        self.admin = admin
        self.proxy = proxy
        self.queue = queue
        self.tenant_id: UUID = uuid.uuid4()
        self.jobs = JobRegistry()
        self.handlers = EventHandlerRegistry()
        self.database = Database()
        self.port = 0

    async def messages(self, *, archived: bool = False) -> list[dict[str, Any]]:
        table = f"queue.{'a' if archived else 'q'}_{self.queue}"
        rows = await self.admin.fetch(f"SELECT message FROM {table} ORDER BY msg_id")  # noqa: S608
        return [json.loads(row["message"]) for row in rows]

    async def is_done(self) -> bool:
        return await self.messages() == []

    async def enqueue(self, name: str) -> None:
        await enqueue_job(
            self.admin,
            queue=self.queue,
            handler=name,
            tenant_id=self.tenant_id,
            event_id=uuid.uuid4(),
        )

    async def is_ready(self) -> bool:
        return (await _ask(self.port, "/ready"))[0] == 200

    async def is_unready(self) -> bool:
        return not await self.is_ready()

    @contextlib.asynccontextmanager
    async def working(self, *, lease_seconds: int = 60) -> AsyncIterator[None]:
        """All loops of a worker; each must still run at the end, and stop when told."""
        dsn, stop = self.proxy.dsn, asyncio.Event()
        shared: dict[str, Any] = {"stop_event": stop, "database": self.database}
        settings = RunnerSettings(
            database_url=SecretStr(dsn),
            queues=(self.queue,),
            pool_max_size=2,
            visibility_timeout_seconds=lease_seconds,
        )
        with acting_as(Component.WORKER):
            loops = [
                asyncio.create_task(loop)
                for loop in (
                    run_forever(
                        DispatcherSettings(database_url=SecretStr(dsn), poll_interval_seconds=0.1),
                        tenant_ids=[self.tenant_id],
                        **shared,
                    ),
                    run_forever_runner(
                        settings,
                        handlers=self.handlers,
                        jobs=self.jobs,
                        watch=lambda task: None,
                        **shared,
                    ),
                    run_forever_scheduler(
                        SchedulerSettings(database_url=SecretStr(dsn), schedule_interval_seconds=5),
                        schedules=ScheduleRegistry(),
                        **shared,
                    ),
                    run_forever_cleanup(interval_seconds=0.1, **shared),
                    run_forever_index_builder(poll_seconds=0.1, **shared),
                )
            ]
        try:
            async with answering(self.database, 0) as port:
                assert port
                self.port = port
                yield
                assert [task for task in loops if task.done()] == []
                stop.set()
                async with asyncio.timeout(PATIENCE):
                    await asyncio.gather(*loops)
        finally:
            # Told as well, because a loop whose connection breaks at the same
            # time may lose its cancellation. A step on a silent connection would
            # not end at all.
            stop.set()
            self.proxy.cut()
            for task in loops:
                task.cancel()
            ended, running = await asyncio.wait(loops, timeout=PATIENCE)
            await asyncio.gather(*ended, return_exceptions=True)
            assert not running


@pytest_asyncio.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    # The cleanup and the index builder read their address from the environment.
    monkeypatch.setattr(outage, "_PAUSES", (0.05, 0.1, 0.2))
    admin = await asyncpg.connect(DSN)
    queue = f"t487_{uuid.uuid4().hex[:12]}"
    await job_queue.create_queue(admin, queue)
    try:
        async with database_proxy(DSN) as proxy:
            monkeypatch.setenv("DATABASE_URL", proxy.dsn)
            world = World(admin, proxy, queue)
            yield world
    finally:
        await admin.execute(f"DROP TABLE queue.q_{queue}, queue.a_{queue}")
        await admin.execute("DELETE FROM queue.queues WHERE name = $1", queue)
        for table in ("events.handler_deliveries", "events.dead_letters"):
            await admin.execute(
                f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608
                world.tenant_id,
            )
        await admin.close()


def _register(world: World, kind: str, body: Callable[[Any], Awaitable[None]]) -> str:
    """``body`` as a job with one attempt, on the database when it wants."""
    if kind == "job":

        @job(name="t487.job", retries=0, registry=world.jobs)
        async def on_connection(ctx: runner.HandlerContext) -> None:
            await body(ctx.connection)

    else:

        @job(name="t487.job", retries=0, transaction=False, registry=world.jobs)
        async def detached(ctx: runner.DetachedContext) -> None:
            async with ctx.transaction() as tx:
                await body(tx.connection)

    return "t487.job"


@pytest.mark.parametrize("kind", ["job", "detached"])
@pytest.mark.parametrize(
    "outage_kind", ["restart", "too many clients", "password refused", "read-only", "cut"]
)
async def test_the_worker_waits_and_the_running_job_runs_again_uncounted(
    world: World, caplog: pytest.LogCaptureFixture, outage_kind: str, kind: str
) -> None:
    """The job has a single attempt, so a counted one would end as a dead letter."""
    caplog.set_level(logging.INFO)
    runs: list[str] = []
    running, go_on = asyncio.Event(), asyncio.Event()

    async def work(connection: Any) -> None:
        runs.append("run")
        running.set()
        await go_on.wait()
        await connection.fetchval("SELECT 1")

    await world.enqueue(_register(world, kind, work))
    # Nobody can hand the message back in an outage: it waits for its lease to end.
    async with world.working(lease_seconds=5):
        await asyncio.wait_for(running.wait(), PATIENCE)
        await _until(world.is_ready)
        if outage_kind == "restart":
            await world.proxy.stop()
        elif outage_kind == "cut":
            world.proxy.cut()
        elif outage_kind == "password refused":
            world.proxy.refuse("28P01", "password authentication failed")
        elif outage_kind == "read-only":
            world.proxy.only_read()
        else:
            world.proxy.fill()
        go_on.set()
        if outage_kind != "cut":
            await _until(world.is_unready)
            assert await _ask(world.port, "/ready") == (
                503,
                {"status": "unavailable", "database": "unavailable"},
            )
            assert await _ask(world.port, "/health") == (200, {"status": "ok"})
            asked = world.proxy.asked
            await asyncio.sleep(1)  # several tries of each loop
            if outage_kind in ("too many clients", "password refused"):
                assert world.proxy.asked > asked + 3
            assert caplog.text.count("the database is away") == 1
            assert "the database is back" not in caplog.text
            if outage_kind == "password refused":
                # The connections broke first, which alone would not say why.
                assert "password authentication failed" in caplog.text
            await world.proxy.open()
        await _until(world.is_done)
        await _until(world.is_ready)

    assert runs == ["run", "run"]
    (message,) = await world.messages(archived=True)
    assert message["attempts"] == 0
    assert "runner bug" not in caplog.text
    if outage_kind != "cut":
        assert caplog.text.count("the database is back") == 1


async def test_an_event_handler_that_lost_its_connection_runs_again_uncounted(
    world: World,
) -> None:
    runs: list[int] = []

    async def handler(event: WorkerEvent, ctx: runner.HandlerContext) -> None:
        runs.append(event.attempts)
        if len(runs) == 1:
            world.proxy.cut()
        await ctx.connection.fetchval("SELECT 1")

    world.handlers.register(EventHandlerSpec(event_type="t.Outage", max_attempts=1), handler)
    await job_queue.send(world.admin, world.queue, _event(world))
    async with world.working():
        await _until(world.is_done)

    assert runs == [0, 0]
    assert await _dead_letters(world) == []


def _event(world: World) -> dict[str, Any]:
    return {
        "event_id": str(uuid.uuid4()),
        "tenant_id": str(world.tenant_id),
        "event_type": "t.Outage",
        "payload": {},
    }


async def _dead_letters(world: World) -> list[str]:
    rows = await world.admin.fetch(
        "SELECT last_error FROM events.dead_letters WHERE tenant_id = $1", world.tenant_id
    )
    return [row["last_error"] for row in rows]


@pytest.mark.parametrize("kind", ["job", "detached"])
async def test_an_error_of_another_server_counts(world: World, kind: str) -> None:
    async def work(connection: Any) -> None:
        raise ConnectionRefusedError("the mail server is away")

    await world.enqueue(_register(world, kind, work))
    async with world.working():
        await _until(world.is_done)

    (error,) = await _dead_letters(world)
    assert "the mail server is away" in error


@pytest.mark.parametrize("kind", ["job", "event"])
async def test_work_that_takes_the_database_down_each_time_runs_out_of_attempts(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The next attempts, each a message of its own, do not start to count anew."""
    monkeypatch.setattr(runner, "MOST_CLAIMS", 3)
    runs: list[int] = []

    if kind == "job":

        @job(name="t487.breaks", retries=2, base_delay_seconds=0, registry=world.jobs)
        async def breaks(ctx: runner.HandlerContext) -> None:
            runs.append(ctx.attempts)
            world.proxy.cut()
            await ctx.connection.fetchval("SELECT 1")

        await world.enqueue("t487.breaks")
    else:

        async def handler(event: WorkerEvent, ctx: runner.HandlerContext) -> None:
            runs.append(event.attempts)
            world.proxy.cut()
            await ctx.connection.fetchval("SELECT 1")

        world.handlers.register(
            EventHandlerSpec(event_type="t.Outage", max_attempts=3, base_delay_seconds=0), handler
        )
        await job_queue.send(world.admin, world.queue, _event(world))
    async with world.working():
        await _until(world.is_done)

    assert runs == [0, 0, 0, 1, 2]
    assert len(await _dead_letters(world)) == 1


async def test_failures_with_an_outcome_are_no_lost_claims(world: World) -> None:
    """Else a job with many retries would have an outage counted against it."""

    @job(name="t487.fails", retries=2, base_delay_seconds=0, registry=world.jobs)
    async def fails(ctx: runner.HandlerContext) -> None:
        raise ValueError("no")

    await world.enqueue("t487.fails")
    async with world.working():
        await _until(world.is_done)

    messages = await world.messages(archived=True)
    assert [message["attempts"] for message in messages] == [0, 1, 2]
    assert not [message for message in messages if "claims" in message]


async def test_a_loop_that_was_away_looks_for_the_handlers_first(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else it claims messages that no handler can run, and uses up their claims."""
    stop = asyncio.Event()
    link = Database().link("queue", stop)
    runs: list[str] = []

    async def work(connection: Any) -> None:
        runs.append("run")

    await world.enqueue(_register(world, "job", work))

    async def claims() -> int:
        read: int = await world.admin.fetchval(f"SELECT read_ct FROM queue.q_{world.queue}")  # noqa: S608
        return read

    async with outage.open_pool(DSN, max_size=1) as queue, _no_handlers() as handlers:
        link.lost(OSError("refused"))
        with acting_as(Component.WORKER):
            for consume in (
                runner.consume_queue(
                    queue,
                    handlers.pool,
                    queue=world.queue,
                    handlers=world.handlers,
                    jobs=world.jobs,
                    stop_event=stop,
                    link=link,
                ),
                runner.consume_in_places(
                    queue,
                    handlers.pool,
                    queue=world.queue,
                    jobs=world.jobs,
                    number=1,
                    stop_event=stop,
                    link=link,
                ),
            ):
                asked = handlers.asked
                consuming = asyncio.create_task(consume)
                try:
                    await _until(lambda asked=asked: handlers.asked > asked + 2)  # type: ignore[misc]
                finally:
                    stop.set()
                    await asyncio.wait_for(consuming, PATIENCE)
                    stop.clear()
                assert await claims() == 0
    assert runs == []


@contextlib.asynccontextmanager
async def _no_handlers() -> AsyncIterator[Any]:
    """A pool whose server has no room, and the count of those who asked."""

    class Refused:
        def __init__(self, proxy: DatabaseProxy, pool: asyncpg.Pool) -> None:
            self.pool = pool
            self._proxy = proxy

        @property
        def asked(self) -> int:
            return self._proxy.asked

    async with database_proxy(DSN) as proxy, outage.open_pool(proxy.dsn, max_size=1) as pool:
        proxy.fill()
        yield Refused(proxy, pool)


async def test_a_standby_is_left_for_the_server_that_took_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection to it lasts, although the address leads to the new one by now."""
    async with outage.open_pool(DSN, max_size=1) as pool:
        first = await pool.fetchval("SELECT pg_backend_pid()")
        with monkeypatch.context() as patched:
            patched.setattr(
                CheckedConnection, "get_settings", lambda self: SimpleNamespace(in_hot_standby="on")
            )
            with pytest.raises(asyncpg.ReadOnlySQLTransactionError) as refused:
                await pool.fetchval("SELECT 1")
        assert is_away(refused.value)
        assert await pool.fetchval("SELECT pg_backend_pid()") != first


async def test_a_worker_that_starts_during_the_outage_works_after_it(world: World) -> None:
    runs: list[str] = []

    async def work(connection: Any) -> None:
        runs.append("run")

    await world.enqueue(_register(world, "job", work))
    await world.proxy.stop()
    async with world.working():
        await asyncio.sleep(0.5)
        assert await world.is_unready()
        await world.proxy.open()
        await _until(world.is_done)
        await _until(world.is_ready)

    assert runs == ["run"]


async def test_a_worker_stops_during_the_outage(world: World) -> None:
    async with world.working():
        await _until(world.is_ready)
        await world.proxy.stop()
        await _until(world.is_unready)


@contextlib.asynccontextmanager
async def _index_to_build(
    admin: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[str]:
    """An index that an upgrade left to the worker, and whose night has come."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS tst")
    await create_entity_table(admin, "tst", "woutage")
    try:
        with monkeypatch.context() as patched:
            patched.setattr(indexes, "_BUILD_AT_ONCE_BYTES", -1)
            name = await ensure_list_index(admin, "tst", "woutage", "owner_id")
        await _registry(admin, "build_after = now()")
        yield f"tst.{name}"
    finally:
        await admin.execute("DROP TABLE tst.woutage")
        await admin.execute("DELETE FROM core.managed_index WHERE table_name = 'woutage'")


async def _registry(admin: asyncpg.Connection, change: str) -> None:
    await admin.execute(f"UPDATE core.managed_index SET {change} WHERE table_name = 'woutage'")  # noqa: S608


async def test_an_index_build_cut_off_by_an_outage_is_cleaned_up_and_repeated(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The restart ends the build and leaves a broken index, which costs every save."""
    admin = world.admin
    async with _index_to_build(admin, monkeypatch) as name:
        saving = await asyncpg.connect(DSN)
        try:
            await saving.execute("BEGIN; LOCK TABLE tst.woutage IN ROW EXCLUSIVE MODE")
            async with world.working():
                builder: list[int] = []

                async def is_building() -> bool:
                    builder[:] = [
                        row["pid"]
                        for row in await admin.fetch(
                            "SELECT pid FROM pg_stat_progress_create_index"
                            " WHERE relid = 'tst.woutage'::regclass"
                        )
                    ]
                    return bool(builder)

                await _until(is_building)
                await _until(world.is_ready)  # although the build is not over
                await world.proxy.stop()
                await admin.execute("SELECT pg_terminate_backend($1, 10000)", builder[0])
                await _until(lambda: _waits(world, "index builder"))
                await saving.execute("ROLLBACK")
                await world.proxy.open()
                await _until(world.is_ready)

                # The next night: the claim is over, and what is left goes.
                assert await index_is_usable(admin, name) is False
                left = await admin.fetchrow(
                    "SELECT * FROM core.managed_index WHERE table_name = 'woutage'"
                )
                assert left["build_attempts"] == 1
                assert left["drop_after"] < left["build_after"]
                await _registry(admin, "build_claimed_until = NULL, drop_after = now()")
                await _until(lambda: _is_gone(admin, name))

                await _registry(admin, "build_after = now()")
                await _until(lambda: _is_usable(admin, name))
            assert "could not look for indexes to build" not in caplog.text
        finally:
            saving.terminate()


async def _is_gone(admin: asyncpg.Connection, name: str) -> bool:
    return await index_is_usable(admin, name) is None


async def _is_usable(admin: asyncpg.Connection, name: str) -> bool:
    return await index_is_usable(admin, name) is True


async def test_a_connection_that_hangs_is_given_up_while_reading_the_queue(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody says that the network is gone, so only the time limit ends the read."""
    runs: list[str] = []

    async def work(connection: Any) -> None:
        runs.append("run")

    name = _register(world, "job", work)
    async with world.working(lease_seconds=5):
        await _until(world.is_ready)
        world.proxy.fall_silent()
        await _until(lambda: f"says the queue {world.queue}" in caplog.text or _is_lost(world))
        await world.proxy.open()
        await world.enqueue(name)
        await _until(world.is_done)

    assert runs == ["run"]


def _is_lost(world: World) -> bool:
    return _waits(world, f"queue {world.queue}")


def _waits(world: World, name: str) -> bool:
    """Whether the loop ``name`` waits for the database."""
    return any(link.is_lost for link in world.database._links if link.name == name)


@pytest.mark.parametrize("kind", ["job", "detached"])
async def test_a_commit_that_hangs_does_not_keep_the_message(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(runner, "STEP_SECONDS", 0.5)
    monkeypatch.setattr(runner, "CONNECT_SECONDS", 1.0)
    runs: list[str] = []

    async def work(connection: Any) -> None:
        runs.append("run")
        if len(runs) == 1:
            world.proxy.fall_silent()

    await world.enqueue(_register(world, kind, work))
    async with world.working(lease_seconds=5):
        await _until(lambda: bool(runs))
        await _until(lambda: _is_lost(world))
        await world.proxy.open()
        await _until(world.is_done)

    assert len(runs) == 2
    assert await _dead_letters(world) == []


async def test_a_callback_after_the_commit_that_hangs_is_given_up(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async with asyncpg.create_pool(
        DSN, min_size=1, max_size=1, connection_class=CheckedConnection
    ) as pool:
        async with asyncio.timeout(PATIENCE):
            async with engine_transaction_for_job(
                tenant_id=uuid.uuid4(), pool=pool, step_timeout=0.2
            ) as tx:
                tx.on_commit(asyncio.Event().wait)  # type: ignore[arg-type]

    assert tx.committed
    assert "after_commit callbacks took over" in caplog.text


async def test_a_time_zone_that_is_not_found_in_time_gives_the_connection_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It is looked up before the job starts, and a job without an end blocks its queue."""

    async def hangs(connection: Any, **_: Any) -> None:
        await connection.execute("SELECT pg_sleep(600)")

    monkeypatch.setattr("erp_core.db.person_time_zone", hangs)
    async with asyncpg.create_pool(
        DSN, min_size=1, max_size=1, connection_class=CheckedConnection
    ) as pool:
        async with asyncio.timeout(PATIENCE):
            with pytest.raises(asyncpg.PostgresConnectionError) as failed:
                async with engine_transaction_for_job(
                    tenant_id=uuid.uuid4(), pool=pool, step_timeout=0.2
                ):
                    pytest.fail("the job started without its time zone")

    assert is_away(failed.value)


async def test_a_claim_that_was_cut_off_lets_the_others_claim(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Postgres would notice a dead worker only after hours, and it holds the queue's lock."""
    monkeypatch.setattr(job_queue, "_CLAIM_IDLE_MILLISECONDS", 500)
    write, stuck = raw_write, asyncio.Event()

    async def cut_off(*args: Any, **kwargs: Any) -> Any:
        if not stuck.is_set():
            stuck.set()
            await asyncio.Event().wait()
        return await write(*args, **kwargs)

    await enqueue_job(world.admin, queue=world.queue, handler="t.x", tenant_id=world.tenant_id)
    monkeypatch.setattr(job_queue, "raw_write", cut_off)
    connection = await asyncpg.connect(DSN)
    with acting_as(Component.WORKER):
        claim = asyncio.create_task(job_queue.claim_in_turn(connection, world.queue, vt=60))
        try:
            await asyncio.wait_for(stuck.wait(), PATIENCE)
            async with asyncio.timeout(PATIENCE):
                assert await job_queue.claim_in_turn(world.admin, world.queue, vt=60)
        finally:  # it would lock out the end of the test as well
            connection.terminate()
            claim.cancel()
            await asyncio.gather(claim, return_exceptions=True)


def test_the_pauses_grow_to_half_a_minute() -> None:
    assert list(itertools.islice(pauses(), 8)) == [1, 2, 4, 8, 16, 30, 30, 30]


async def test_an_outage_of_several_loops_is_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    database = Database()
    assert not database.is_reached
    first, second = (database.link(name, asyncio.Event()) for name in ("first", "second"))
    first.reached()
    assert not database.is_reached  # the other one has yet to get through
    second.reached()
    assert database.is_reached
    for link in (first, second, first):
        link.lost(OSError("refused"))
        assert not database.is_reached
    first.reached()
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    second.reached()
    assert database.is_reached
    assert ["back" in record.message for record in caplog.records] == [False, True]


async def test_the_pause_grows_until_the_database_is_reached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outage, "_PAUSES", (100.0, 200.0))
    monkeypatch.setattr(time, "monotonic", lambda: 1000.0)
    link = Database().link("loop", asyncio.Event())
    again_at = []
    for step in ("lost", "lost", "lost", "reached", "lost"):
        if step == "reached":
            link.reached()
            continue
        link.lost(OSError())
        again_at.append(link._again_at - 1000.0)
    assert again_at == [100, 200, 200, 100]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (asyncpg.TooManyConnectionsError("x"), True),
        (asyncpg.AdminShutdownError("x"), True),
        (asyncpg.CannotConnectNowError("x"), True),
        (asyncpg.ConnectionDoesNotExistError("x"), True),
        (asyncpg.InterfaceError("connection is closed"), True),
        (asyncpg.InterfaceError("another operation is in progress"), False),
        (asyncpg.InvalidPasswordError("x"), True),
        (asyncpg.InvalidAuthorizationSpecificationError("x"), True),
        (asyncpg.ReadOnlySQLTransactionError("x"), True),
        (asyncpg.InsufficientPrivilegeError("x"), False),
        (asyncpg.QueryCanceledError("x"), False),
        (asyncpg.UniqueViolationError("x"), False),
        (ConnectionRefusedError("x"), None),  # only of a step that asks nobody else
        (ValueError("x"), False),
    ],
)
def test_what_an_outage_looks_like(error: Exception, expected: bool | None) -> None:
    assert is_away(error) is (expected is not False)
    assert was_cut_off(error) is (expected is True)


def test_an_outage_is_found_behind_another_error() -> None:
    error = RuntimeError("could not save")
    error.__cause__ = asyncpg.AdminShutdownError("x")
    assert was_cut_off(error)
    assert issubclass(DatabaseAwayError, OSError)
    assert not issubclass(NoFreeConnectionError, DatabaseAwayError)


def test_each_kind_of_reason_is_logged_once_in_an_outage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A password that is changed shows only when a loop connects again."""
    link = Database().link("scheduler", asyncio.Event())

    def outage_with(*errors: Exception) -> list[str]:
        caplog.clear()
        for error in errors:
            link.lost(error)
        link.reached()
        return [record.getMessage() for record in caplog.records]

    closed = DatabaseAwayError("the connection was closed")
    refused = asyncpg.InvalidPasswordError("password authentication failed")
    for _ in range(2):  # the next outage starts anew
        first, second, back = outage_with(closed, closed, refused, closed, refused)
        assert first.startswith("the database is away")
        assert "the connection was closed" in first
        assert second.startswith("the database is still away, says the scheduler")
        assert "password authentication failed" in second
        assert back.startswith("the database is back")


@pytest.mark.parametrize("kind", ["job", "detached"])
async def test_the_log_has_the_error_that_cut_a_job_short(
    world: World, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    """A job that writes in a transaction it made read-only has lost no connection."""
    runs: list[str] = []

    async def work(connection: Any) -> None:
        runs.append("run")
        if len(runs) == 1:
            raise asyncpg.ReadOnlySQLTransactionError("cannot execute UPDATE in a test")

    await world.enqueue(_register(world, kind, work))
    async with world.working(lease_seconds=5):
        await _until(world.is_done)

    assert runs == ["run", "run"]
    (line,) = [text for text in caplog.messages if "this was no attempt" in text]
    assert "job t487.job" in line
    assert line.count("was cut short by the database (ReadOnlySQLTransactionError") == 1
    assert line.count("cut short") == 1
    assert "cannot execute UPDATE in a test" in line


async def test_the_health_routes_answer_only_what_they_know() -> None:
    database = Database()
    async with answering(database, 0) as port:
        assert port
        assert await _ask(port, "/health") == (200, {"status": "ok"})
        assert (await _ask(port, "/ready"))[0] == 503
        database.link("loop", asyncio.Event()).reached()
        assert await _ask(port, "/ready?x=1") == (200, {"status": "ok", "database": "ok"})
        assert (await _ask(port, "/metrics"))[0] == 404
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"\r\n\r\n")
        assert (await reader.read()).startswith(b"HTTP/1.1 404")
        writer.close()
    async with answering(database, None) as off:
        assert off is None
