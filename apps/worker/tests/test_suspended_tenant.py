"""What the worker does for a suspended tenant, and for people put out of one (#397).

It starts none of its jobs and none of its events: they stay where they are and
run after it is reopened. Schedules it misses are not made up for. Only the
cleaning goes on.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core import queue as job_queue
from erp_core.data import Component, acting_as
from erp_core.db import CheckedConnection
from erp_core.events import EventHandlerRegistry
from erp_core.identity import set_identity_directory
from erp_core.jobs import JobRegistry, ScheduleRegistry, get_schedules, job, scheduled
from erp_core.kernel.session_end import send_end_sessions
from erp_core.modules.discovery import discover_modules
from erp_core.modules.registration import register_modules
from erp_core.queue import enqueue_job
from erp_core.registries import module_entries
from erp_core.testing.identity import DatabaseIdentityDirectory
from erp_worker import main as _main  # noqa: F401  registers the worker's own jobs
from erp_worker.dispatcher import dispatch_batch
from erp_worker.runner import (
    HandlerContext,
    consume_in_places,
    consume_queue,
)
from erp_worker.scheduler import run_tick
from erp_worker.sessions import RETRY_SECONDS, end_sessions

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
PATIENCE = 60

pytestmark = pytest.mark.db


class World:
    """An open tenant, a suspended one, and a queue only this test reads."""

    def __init__(self, admin: asyncpg.Connection, queue: str) -> None:
        self.admin, self.queue = admin, queue
        self.open, self.shut = uuid.uuid4(), uuid.uuid4()

    async def set_status(self, tenant_id: UUID, status: str) -> None:
        await self.admin.execute(
            "UPDATE core.tenant SET status = $2 WHERE id = $1", tenant_id, status
        )

    async def waiting(self, queue: str | None = None) -> list[dict[str, Any]]:
        """The messages of both tenants that are still queued."""
        rows = await self.admin.fetch(
            f"SELECT message FROM queue.q_{queue or self.queue}"  # noqa: S608 own names
            " WHERE message->>'tenant_id' = ANY($1) ORDER BY msg_id",
            [str(self.open), str(self.shut)],
        )
        return [json.loads(row["message"]) for row in rows]


@pytest_asyncio.fixture
async def world() -> AsyncIterator[World]:
    admin = await asyncpg.connect(DSN)
    made = World(admin, f"t397_{uuid.uuid4().hex[:12]}")
    await job_queue.create_queue(admin, made.queue)
    for tenant_id, status in ((made.open, "active"), (made.shut, "suspended")):
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug, status) VALUES ($1, 'Worker 397', $2, $3)",
            tenant_id,
            f"t397-{tenant_id.hex[:12]}",
            status,
        )
    try:
        yield made
    finally:
        both = [made.open, made.shut]
        await admin.execute(f"DROP TABLE queue.q_{made.queue}, queue.a_{made.queue}")
        await admin.execute("DELETE FROM queue.queues WHERE name = $1", made.queue)
        await admin.execute("DELETE FROM queue.turns WHERE queue = $1", made.queue)
        for table in ("queue.q_default", "queue.q_events"):
            await admin.execute(
                f"DELETE FROM {table} WHERE message->>'tenant_id' = ANY($1)",  # noqa: S608
                [str(tenant_id) for tenant_id in both],
            )
        for table in ("events.schedule_state", "events.outbox", "events.dead_letters"):
            await admin.execute(
                f"DELETE FROM {table} WHERE tenant_id = ANY($1::uuid[])",  # noqa: S608
                both,
            )
        await admin.execute("DELETE FROM core.tenant WHERE id = ANY($1::uuid[])", both)
        await admin.close()


#: The ``long`` queue is consumed in another way than the others.
both_ways = pytest.mark.parametrize("in_places", [False, True])


@asynccontextmanager
async def _consumer(
    world: World, jobs: JobRegistry, *, in_places: bool = False
) -> AsyncIterator[None]:
    stop = asyncio.Event()
    async with (
        asyncpg.create_pool(DSN, min_size=1, max_size=3 if in_places else 1) as worker_pool,
        asyncpg.create_pool(
            DSN, min_size=1, max_size=2, connection_class=CheckedConnection
        ) as engine_pool,
    ):
        consume = (
            consume_in_places(
                worker_pool, engine_pool, queue=world.queue, jobs=jobs, number=2, stop_event=stop
            )
            if in_places
            else consume_queue(
                worker_pool,
                engine_pool,
                queue=world.queue,
                handlers=EventHandlerRegistry(),
                jobs=jobs,
                stop_event=stop,
            )
        )
        with acting_as(Component.WORKER):
            task = asyncio.create_task(consume)
        try:
            yield
        finally:
            stop.set()
            async with asyncio.timeout(PATIENCE):
                await task


async def _until(ran: list[Any], count: int) -> None:
    async with asyncio.timeout(PATIENCE):
        while len(ran) < count:  # noqa: ASYNC110 the job runs in another task
            await asyncio.sleep(0.02)


async def _left(world: World, count: int) -> list[dict[str, Any]]:
    """What is still queued once no more than ``count`` are: a job runs before it is archived."""
    async with asyncio.timeout(PATIENCE):
        while len(left := await world.waiting()) > count:  # noqa: ASYNC110 the worker archives
            await asyncio.sleep(0.02)
    return left


async def _enqueue(world: World, tenant_id: UUID, **options: Any) -> int:
    return await enqueue_job(
        world.admin,
        queue=world.queue,
        handler="t397.work",
        tenant_id=tenant_id,
        **options,
    )


@both_ways
async def test_jobs_wait_and_run_once_it_is_reopened(world: World, in_places: bool) -> None:
    ran: list[UUID] = []
    jobs = JobRegistry()

    @job(name="t397.work", registry=jobs)
    async def work(ctx: HandlerContext) -> None:
        ran.append(ctx.tenant_id)

    await _enqueue(world, world.shut)
    await _enqueue(world, world.open)
    async with _consumer(world, jobs, in_places=in_places):
        await _until(ran, 1)
        await _enqueue(world, world.open)
        await _until(ran, 2)
        # The older message held up nobody and is there as it was.
        assert ran == [world.open, world.open]
        [left] = await _left(world, 1)
        assert (left["tenant_id"], left["attempts"]) == (str(world.shut), 0)

        await world.set_status(world.shut, "active")
        await _until(ran, 3)
    assert ran[-1] == world.shut
    assert await world.waiting() == []


@both_ways
async def test_a_job_that_cleans_runs_all_the_same(world: World, in_places: bool) -> None:
    ran: list[UUID] = []
    jobs = JobRegistry()

    @job(name="t397.work", registry=jobs)
    async def work(ctx: HandlerContext) -> None:
        ran.append(ctx.tenant_id)

    await _enqueue(world, world.shut, while_suspended=True)
    async with _consumer(world, jobs, in_places=in_places):
        await _until(ran, 1)
    assert await world.waiting() == []


@both_ways
async def test_a_running_job_finishes_and_the_next_does_not_start(
    world: World, in_places: bool
) -> None:
    """Also when both were read in one batch, before the tenant was suspended."""
    await world.set_status(world.shut, "active")
    ran: list[UUID] = []
    started, go_on = asyncio.Event(), asyncio.Event()
    jobs = JobRegistry()

    @job(name="t397.work", registry=jobs)
    async def work(ctx: HandlerContext) -> None:
        started.set()
        await go_on.wait()
        ran.append(ctx.tenant_id)

    for _ in range(2):
        await _enqueue(world, world.shut)
    async with _consumer(world, jobs, in_places=in_places):
        async with asyncio.timeout(PATIENCE):
            await started.wait()
        await world.set_status(world.shut, "suspended")
        go_on.set()
        await _until(ran, 1)
        await _enqueue(world, world.open)
        await _until(ran, 2)
    assert ran == [world.shut, world.open]
    [left] = await world.waiting()
    assert left["tenant_id"] == str(world.shut)


async def _dispatch_all(world: World) -> None:
    """Dispatch as the worker does, for all tenants, until nothing more goes out."""
    async with asyncio.timeout(PATIENCE):
        while await dispatch_batch(world.admin):
            pass


async def test_events_wait_in_the_outbox(world: World) -> None:
    both = [world.open, world.shut]
    for tenant_id in both:
        await world.admin.execute(
            "INSERT INTO events.outbox (tenant_id, event_type) VALUES ($1, 'crm.Customer.created')",
            tenant_id,
        )
    await _dispatch_all(world)
    assert [body["tenant_id"] for body in await world.waiting("events")] == [str(world.open)]

    await world.set_status(world.shut, "active")
    await _dispatch_all(world)
    assert {body["tenant_id"] for body in await world.waiting("events")} == {
        str(tenant_id) for tenant_id in both
    }


@pytest.fixture
def schedules() -> ScheduleRegistry:
    registry = ScheduleRegistry()
    jobs = JobRegistry()

    @scheduled("* * * * *", name="t397.work", registry=jobs, schedule_registry=registry)
    async def work(ctx: HandlerContext) -> None: ...

    @scheduled(
        "* * * * *",
        name="t397.clean",
        while_suspended=True,
        registry=jobs,
        schedule_registry=registry,
    )
    async def clean(ctx: HandlerContext) -> None: ...

    return registry


async def test_only_cleaning_is_scheduled_and_nothing_is_made_up_for(
    world: World, schedules: ScheduleRegistry
) -> None:
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    both = [world.open, world.shut]

    async def tick(minute: int) -> set[tuple[str, str]]:
        await world.admin.execute(
            "DELETE FROM queue.q_default WHERE message->>'tenant_id' = ANY($1)",
            [str(tenant_id) for tenant_id in both],
        )
        await run_tick(world.admin, schedules, now=now + timedelta(minutes=minute), tenant_ids=both)
        sent = await world.waiting("default")
        assert all(
            body.get("while_suspended", False) is (body["handler"] == "t397.clean") for body in sent
        )
        named = {str(world.open): "open", str(world.shut): "shut"}
        assert len(sent) == len({(body["handler"], body["tenant_id"]) for body in sent})
        return {(body["handler"], named[body["tenant_id"]]) for body in sent}

    while_shut = {("t397.work", "open"), ("t397.clean", "open"), ("t397.clean", "shut")}
    for minute in range(3):
        assert await tick(minute) == while_shut
    await world.set_status(world.shut, "active")
    # Nothing at once for the minutes it was shut; one run from the next on.
    assert await tick(2) == set()
    assert await tick(3) == while_shut | {("t397.work", "shut")}


async def test_only_what_deletes_expired_things_runs_while_suspended() -> None:
    """Everything else that is installed is skipped."""
    installed = await register_modules(
        module_entries(discover_modules()),
        job_registry=JobRegistry(),
        schedule_registry=ScheduleRegistry(),
    )
    every = [*get_schedules().ordered(), *installed.schedules.ordered()]
    assert {spec.name for spec, _ in every if spec.while_suspended} == {
        "audit.maintenance",
        "core.attachment_cleanup",
        "compliance.purge_expired",
        "import_export.delete_expired_files",
        "notifications.prune",
        "printing.delete_leftovers",
        "reporting.delete_expired_files",
        "webhooks.prune",
    }


async def test_nothing_is_made_up_for_when_every_tenant_was_suspended(
    world: World, schedules: ScheduleRegistry
) -> None:
    """Then nobody else's run says which minutes are over: the missed ones are written down."""
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)

    async def work_sent(minute: int) -> int:
        at = now + timedelta(minutes=minute)
        await run_tick(world.admin, schedules, now=at, tenant_ids=[world.shut])
        sent = await world.waiting("default")
        return len([body for body in sent if body["handler"] == "t397.work"])

    assert [await work_sent(minute) for minute in range(3)] == [0, 0, 0]
    await world.set_status(world.shut, "active")
    assert await work_sent(2) == 0
    assert await work_sent(3) == 1


# --- ending the sessions of people who were put out -------------------------------------


class _Directory(DatabaseIdentityDirectory):
    def __init__(self) -> None:
        super().__init__()
        self.ended: list[UUID] = []
        self.away = False
        self.made = datetime.now(UTC)

    async def revoke_sessions(self, user_id: UUID, *, before: datetime | None = None) -> int:
        if self.away:
            raise errors.IntegrationError("the sign-in service does not answer")
        # Only what the person had when they were put out.
        assert before is not None
        assert self.made <= before <= datetime.now(UTC)
        self.ended.append(user_id)
        return 1


@pytest.fixture
def directory() -> Iterator[_Directory]:
    made = _Directory()
    set_identity_directory(made)
    try:
        yield made
    finally:
        set_identity_directory(DatabaseIdentityDirectory())


async def _member(world: World, tenant_id: UUID, user_id: UUID, *, active: bool) -> None:
    await world.admin.execute(
        'INSERT INTO core."user" (id) VALUES ($1) ON CONFLICT DO NOTHING', user_id
    )
    role = uuid.uuid4()
    await world.admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Clerk')", role, tenant_id
    )
    await world.admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role,
    )
    await world.admin.execute(
        "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, deactivated_at)"
        " VALUES ($1, $2, $3, CASE WHEN $3 THEN NULL ELSE now() END)",
        tenant_id,
        user_id,
        active,
    )


@asynccontextmanager
async def _asked_to_end(world: World, user_id: UUID) -> AsyncIterator[None]:
    """The worker at work on the job the API sends, on this test's own queue."""
    jobs = JobRegistry()
    jobs.register(end_sessions.__job_spec__, end_sessions)  # type: ignore[attr-defined]
    await send_end_sessions(world.admin, tenant_id=world.shut, user_id=user_id)
    await world.admin.execute(
        f"WITH moved AS (DELETE FROM queue.q_default WHERE message->>'tenant_id' = $1"  # noqa: S608
        f" RETURNING message) INSERT INTO queue.q_{world.queue} (message, vt)"
        " SELECT message, clock_timestamp() FROM moved",
        str(world.shut),
    )
    async with _consumer(world, jobs):
        yield


async def test_sessions_end_when_nothing_is_left_to_work_in(
    world: World, directory: _Directory
) -> None:
    """Also for a member of a suspended tenant: this is about the person."""
    user_id = uuid.uuid4()
    await _member(world, world.shut, user_id, active=False)
    async with _asked_to_end(world, user_id):
        await _until(directory.ended, 1)
    assert directory.ended == [user_id]


async def test_sessions_go_on_while_another_tenant_is_left(
    world: World, directory: _Directory
) -> None:
    user_id = uuid.uuid4()
    await _member(world, world.shut, user_id, active=False)
    await _member(world, world.open, user_id, active=True)
    async with _asked_to_end(world, user_id):
        await _left(world, 0)
    assert directory.ended == []


async def test_sessions_go_on_while_a_suspended_tenant_is_left(
    world: World, directory: _Directory
) -> None:
    """It may be reopened, and its page is where they are told so."""
    user_id = uuid.uuid4()
    await _member(world, world.open, user_id, active=False)
    await _member(world, world.shut, user_id, active=True)
    async with _asked_to_end(world, user_id):
        await _left(world, 0)
    assert directory.ended == []


async def test_it_is_tried_again_however_long_the_sign_in_service_is_away(
    world: World, directory: _Directory
) -> None:
    user_id = uuid.uuid4()
    directory.away = True
    # Never read: the worker puts it back as a new message. The one it holds is not meant.
    put_back = (
        f"SELECT count(*) FROM queue.q_{world.queue} WHERE read_ct = 0"  # noqa: S608 own name
        f" AND vt > clock_timestamp() + interval '{RETRY_SECONDS // 2} seconds'"
    )
    async with _asked_to_end(world, user_id):
        for failed in range(1, 9):  # more often than a job may fail
            async with asyncio.timeout(PATIENCE):
                while not await world.admin.fetchval(put_back):  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            directory.away = failed < 8
            await world.admin.execute(
                f"UPDATE queue.q_{world.queue} SET vt = clock_timestamp()"  # noqa: S608
            )
        await _until(directory.ended, 1)
    assert directory.ended == [user_id]
