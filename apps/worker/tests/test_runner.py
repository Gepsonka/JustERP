"""Tests for erp_worker.runner + scheduler (issue #30, ARCHITECTURE.md §13.3).

Acceptance criteria: handler failures retry without duplicating side
effects. Each test uses random tenant ids (``events`` tables have no
foreign keys) and removes every row and queue message it creates, so the
shared local database stays clean for other agents' suites.

Queue visibility: requeued messages can carry a queue delay, so tests read
the raw ``queue.q_*`` tables (like ``test_dispatcher`` does) instead of
depending on queue read visibility.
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
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import queue as job_queue
from erp_core.data import NOW, Component, Table, acting_as, insert
from erp_core.data.connection import REFUSAL_SECONDS
from erp_core.db import (
    CheckedConnection,
    EngineTransaction,
    NoFreeConnectionError,
    engine_transaction_for_job,
)
from erp_core.events import (
    EventHandlerRegistry,
    EventHandlerSpec,
    TryLaterError,
    WorkerEvent,
)
from erp_core.jobs import JobRegistry, ScheduleRegistry, job, scheduled
from erp_core.kernel.record_copies import ERROR_REMOVED, forget_copies
from erp_core.outbox import emit_event
from erp_worker import runner
from erp_worker.dispatcher import dispatch_batch
from erp_worker.runner import (
    DetachedContext,
    HandlerContext,
    HandlerTimeoutError,
    QueueConnection,
    consume_queue,
    enqueue_job,
    process_message,
    scheduled_tick_id,
)
from erp_worker.scheduler import run_tick

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WORKER_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)
ENGINE_DSN = WORKER_DSN

pytestmark = pytest.mark.db

#: Only a hang takes this long, also on a busy machine.
PATIENCE = 60

MANAGED_QUEUES = ("events", "default", "long")

#: Queue names are identifiers and cannot be bound parameters, so dynamic
#: SQL is restricted to this map.
QUEUE_TABLES = {
    "events": "queue.q_events",
    "default": "queue.q_default",
    "long": "queue.q_long",
}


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
async def engine_pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(
        ENGINE_DSN,
        min_size=1,
        max_size=5,
        statement_cache_size=0,
        connection_class=CheckedConnection,
    )
    try:
        yield pool
    finally:
        await pool.close()


class RunnerSeed:
    """Tracks tenants, messages and runtime rows one test creates."""

    def __init__(self, admin: asyncpg.Connection) -> None:
        self._admin = admin
        self.tenant_ids: list[UUID] = []
        self.real_tenant_ids: list[UUID] = []

    def new_tenant(self) -> UUID:
        tenant_id = uuid.uuid4()
        self.tenant_ids.append(tenant_id)
        return tenant_id

    async def make_real_tenant(self, slug_prefix: str = "runner") -> UUID:
        """Insert a real ``core.tenant`` row (the scheduler reads the table)."""
        tenant_id = uuid.uuid4()
        await self._admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            f"Runner {tenant_id.hex[:8]}",
            f"{slug_prefix}-{tenant_id.hex[:12]}",
        )
        self.tenant_ids.append(tenant_id)
        self.real_tenant_ids.append(tenant_id)
        return tenant_id

    async def table_msgs(self, queue: str) -> list[tuple[int, dict[str, Any]]]:
        """My messages still on ``queue`` (never a queue read: the shared
        queues hold other suites' messages, and a global read would consume
        their visibility budget or, worse, process their rows).
        """
        rows = await self._admin.fetch(
            f"SELECT msg_id, message FROM {QUEUE_TABLES[queue]}"
            " WHERE message->>'tenant_id' = ANY($1)",
            [str(t) for t in self.tenant_ids],
        )
        return [(int(row["msg_id"]), json.loads(row["message"])) for row in rows]

    async def table_bodies(self, queue: str) -> list[dict[str, Any]]:
        return [body for _, body in await self.table_msgs(queue)]

    async def delivery_rows(self, tenant_id: UUID, handler: str) -> list[asyncpg.Record]:
        rows = await self._admin.fetch(
            "SELECT tenant_id, handler, event_id, attempts, finished_at"
            " FROM events.handler_deliveries WHERE tenant_id = $1 AND handler = $2",
            tenant_id,
            handler,
        )
        return list(rows)

    async def dead_letters(self, tenant_id: UUID) -> list[asyncpg.Record]:
        rows = await self._admin.fetch(
            "SELECT tenant_id, queue, handler, event_id, attempts, last_error"
            " FROM events.dead_letters WHERE tenant_id = $1",
            tenant_id,
        )
        return list(rows)

    async def traces(self, tenant_id: UUID) -> int:
        """How often :func:`_leave_a_trace` was committed."""
        count = await self._admin.fetchval(
            "SELECT count(*) FROM events.schedule_state WHERE tenant_id = $1", tenant_id
        )
        return int(count)

    async def send_event_body(
        self, worker_conn: asyncpg.Connection, body: Mapping[str, Any]
    ) -> int:
        return await job_queue.send(worker_conn, "events", dict(body))

    async def cleanup(self) -> None:
        try:
            for queue in MANAGED_QUEUES:
                msg_ids = await self._admin.fetch(
                    f"SELECT msg_id FROM {QUEUE_TABLES[queue]}"
                    " WHERE message->>'tenant_id' = ANY($1)",
                    [str(t) for t in self.tenant_ids],
                )
                for row in msg_ids:
                    await job_queue.archive(self._admin, queue, row["msg_id"])
        finally:
            try:
                if self.tenant_ids:
                    for table in (
                        "events.handler_deliveries",
                        "events.dead_letters",
                        "events.schedule_state",
                    ):
                        await self._admin.execute(
                            f"DELETE FROM {table} WHERE tenant_id = ANY($1::uuid[])",
                            self.tenant_ids,
                        )
            finally:
                if self.real_tenant_ids:
                    await self._admin.execute(
                        "DELETE FROM core.tenant WHERE id = ANY($1::uuid[])",
                        self.real_tenant_ids,
                    )


@pytest_asyncio.fixture
async def seed(admin: asyncpg.Connection) -> AsyncIterator[RunnerSeed]:
    state = RunnerSeed(admin)
    try:
        yield state
    finally:
        await state.cleanup()


def _body(record: asyncpg.Record) -> dict[str, Any]:
    message = record["message"]
    return json.loads(message) if isinstance(message, str) else dict(message)


def _register_flaky(
    handlers: EventHandlerRegistry,
    calls: list[str],
    *,
    event_type: str = "t.Order.submitted",
    fail_times: int = 1,
) -> str:
    """Register a handler that fails ``fail_times`` then records one effect."""

    async def flaky(event: WorkerEvent, ctx: HandlerContext) -> None:
        if len([c for c in calls if c == "fail"]) < fail_times:
            calls.append("fail")
            raise RuntimeError("boom")
        calls.append(f"ran:{event.event_id}")

    spec = EventHandlerSpec(event_type=event_type, max_attempts=6, base_delay_seconds=0.0)
    handlers.register(spec, flaky)
    return f"{flaky.__module__}.{flaky.__qualname__}"


def _event_body(tenant_id: UUID, event_id: UUID, event_type: str) -> dict[str, Any]:
    return {
        "event_id": str(event_id),
        "tenant_id": str(tenant_id),
        "event_type": event_type,
    }


#: A table the test handlers write to, inside their transaction.
TRACES = Table("events.schedule_state", columns=("last_enqueued_at",), key=("schedule",))


async def _leave_a_trace(ctx: HandlerContext) -> None:
    row = {"schedule": "t403", "last_enqueued_at": NOW}
    await insert(ctx.connection, TRACES, row, tenant_id=ctx.tenant_id)


async def _process_msg(
    worker_conn: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    queue: str,
    queue_msg_id: int,
    body: dict[str, Any],
    handlers: EventHandlerRegistry,
    jobs: JobRegistry,
) -> None:
    """Run one of my messages through the runner (by id, never by read)."""
    await process_message(
        worker_conn,
        engine_pool,
        queue=queue,
        queue_msg_id=queue_msg_id,
        body=body,
        handlers=handlers,
        jobs=jobs,
    )


async def _only_msg(seed: RunnerSeed, queue: str) -> tuple[int, dict[str, Any]]:
    """The single message of mine expected on ``queue``."""
    msgs = await seed.table_msgs(queue)
    assert len(msgs) == 1, f"expected one message on {queue}, got {len(msgs)}"
    return msgs[0]


async def test_retry_then_succeed_runs_side_effect_once(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """A failing handler retries and the side effect runs exactly once."""
    tenant_id = seed.new_tenant()
    event_id = uuid.uuid4()
    calls: list[str] = []
    handlers = EventHandlerRegistry()
    handler_name = _register_flaky(handlers, calls, fail_times=1)
    jobs = JobRegistry()

    first_body = _event_body(tenant_id, event_id, "t.Order.submitted")
    first_id = await seed.send_event_body(worker, first_body)

    # First attempt fails: the message is requeued with attempts=1 and no
    # delivery row survives the rolled-back transaction.
    await _process_msg(worker, engine_pool, "events", first_id, first_body, handlers, jobs)
    assert [c for c in calls if c == "fail"] == ["fail"]
    assert [c for c in calls if c.startswith("ran:")] == []
    assert await seed.delivery_rows(tenant_id, handler_name) == []
    requeued = await seed.table_bodies("events")
    assert len(requeued) == 1
    assert requeued[0]["attempts"] == {handler_name: 1}
    assert (
        int(
            await worker.fetchval("SELECT count(*) FROM queue.q_events WHERE msg_id = $1", first_id)
        )
        == 0
    )

    # Retry succeeds: the side effect runs once and the delivery commits.
    retry_id, retry_body = await _only_msg(seed, "events")
    await _process_msg(worker, engine_pool, "events", retry_id, retry_body, handlers, jobs)
    assert [c for c in calls if c.startswith("ran:")] == [f"ran:{event_id}"]
    rows = await seed.delivery_rows(tenant_id, handler_name)
    assert len(rows) == 1
    assert rows[0]["event_id"] == event_id
    assert rows[0]["finished_at"] is not None
    assert await seed.table_bodies("events") == []

    # Redelivery of the same event skips: the side effect never runs again.
    redeliver_body = _event_body(tenant_id, event_id, "t.Order.submitted")
    redeliver_id = await seed.send_event_body(worker, redeliver_body)
    await _process_msg(worker, engine_pool, "events", redeliver_id, redeliver_body, handlers, jobs)
    assert [c for c in calls if c.startswith("ran:")] == [f"ran:{event_id}"]
    assert await seed.table_bodies("events") == []


@dataclass
class StoredEvent:
    """An event about a record, with its payload in the outbox and a message in the queue."""

    seed: RunnerSeed
    admin: asyncpg.Connection
    tenant_id: UUID
    record_id: UUID
    event_id: UUID
    values: dict[str, Any]
    handlers: EventHandlerRegistry = field(default_factory=EventHandlerRegistry)
    jobs: JobRegistry = field(default_factory=JobRegistry)

    def on_event(self, fn: Callable[..., Awaitable[object]]) -> None:
        """Have ``fn`` handle the event, with a single attempt."""
        self.handlers.register(EventHandlerSpec("t568.Person.updated", max_attempts=1), fn)

    async def anonymize(self) -> int:
        async with self.admin.transaction():
            return await forget_copies(
                self.admin, tenant_id=self.tenant_id, records={"t568.Person": [self.record_id]}
            )

    async def deliver(self, worker: asyncpg.Connection, pool: asyncpg.Pool) -> None:
        """Process the only message there is, whatever brought it there."""
        msg_id, body = await _only_msg(self.seed, "events")
        await _process_msg(worker, pool, "events", msg_id, body, self.handlers, self.jobs)


@pytest_asyncio.fixture
async def stored(seed: RunnerSeed, admin: asyncpg.Connection) -> AsyncIterator[StoredEvent]:
    tenant_id = await seed.make_real_tenant()
    # As every tenant that was not made with plain SQL.
    await admin.execute("INSERT INTO core.tenant_erasures (tenant_id) VALUES ($1)", tenant_id)
    record_id, values = uuid.uuid4(), {"values": {"email": "old-568@example.com"}}
    event_id = await emit_event(
        admin,
        tenant_id=tenant_id,
        event_type="t568.Person.updated",
        payload=values,
        entity_key="t568.Person",
        document_id=record_id,
    )
    await dispatch_batch(admin, tenant_ids=[tenant_id])
    yield StoredEvent(seed, admin, tenant_id, record_id, event_id, values)
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)


async def test_the_handler_gets_the_payload_from_the_outbox(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, stored: StoredEvent
) -> None:
    seen: list[WorkerEvent] = []

    @stored.on_event
    async def look(event: WorkerEvent, ctx: HandlerContext) -> None:
        seen.append(event)

    [body] = await stored.seed.table_bodies("events")
    assert "payload" not in body
    await stored.deliver(worker, engine_pool)
    assert (seen[0].payload, seen[0].emptied) == (stored.values, False)
    assert seen[0].records == (f"t568.Person:{stored.record_id}",)


async def test_after_an_anonymization_the_handler_runs_without_the_old_values(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, stored: StoredEvent
) -> None:
    seen: list[WorkerEvent] = []

    @stored.on_event
    async def look(event: WorkerEvent, ctx: HandlerContext) -> None:
        seen.append(event)

    assert await stored.anonymize() == 1
    await stored.deliver(worker, engine_pool)
    assert (seen[0].payload, seen[0].emptied) == ({}, True)
    assert (seen[0].event_type, seen[0].document_id) == ("t568.Person.updated", stored.record_id)


async def test_a_handler_that_overlaps_an_anonymization_starts_again(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, stored: StoredEvent
) -> None:
    """What it did with the old values is undone, and that is no failed attempt."""
    seen: list[bool] = []

    @stored.on_event
    async def keep(event: WorkerEvent, ctx: HandlerContext) -> None:
        await _leave_a_trace(ctx)
        seen.append(event.emptied)
        if len(seen) == 1:
            await stored.anonymize()

    await stored.deliver(worker, engine_pool)
    assert await stored.seed.traces(stored.tenant_id) == 0
    await stored.deliver(worker, engine_pool)
    assert seen == [False, True]
    assert await stored.seed.traces(stored.tenant_id) == 1
    assert await stored.seed.dead_letters(stored.tenant_id) == []


async def test_a_handler_does_not_wait_for_an_anonymization_to_finish(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    stored: StoredEvent,
) -> None:
    @stored.on_event
    async def keep(event: WorkerEvent, ctx: HandlerContext) -> None:
        await _leave_a_trace(ctx)

    async with admin.transaction():
        await stored.anonymize()
        async with asyncio.timeout(20):
            await stored.deliver(worker, engine_pool)
    assert await stored.seed.traces(stored.tenant_id) == 0
    await stored.deliver(worker, engine_pool)
    assert await stored.seed.traces(stored.tenant_id) == 1


@pytest.mark.parametrize("when", ["before", "during", "after"])
async def test_a_dead_letter_does_not_keep_what_an_error_quotes(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    stored: StoredEvent,
    when: str,
) -> None:
    @stored.on_event
    async def refuse(event: WorkerEvent, ctx: HandlerContext) -> None:
        raise RuntimeError(f"cannot use {event.payload or 'nothing'}")

    if when == "before":
        await stored.anonymize()
    if when == "during":
        async with admin.transaction():
            await stored.anonymize()
            await stored.deliver(worker, engine_pool)
    else:
        await stored.deliver(worker, engine_pool)
    if when == "after":
        [letter] = await stored.seed.dead_letters(stored.tenant_id)
        assert "old-568@example.com" in letter["last_error"]
        assert await stored.anonymize() == 2
    [letter] = await stored.seed.dead_letters(stored.tenant_id)
    if when == "before":
        assert "cannot use nothing" in letter["last_error"]
    else:
        assert letter["last_error"] == ERROR_REMOVED
    assert letter["event_id"] == stored.event_id


@pytest.mark.parametrize("names", ["no record", "another record"])
async def test_an_error_goes_even_if_the_event_does_not_name_the_record_it_quotes(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    names: str,
) -> None:
    tenant_id = await seed.make_real_tenant()
    about: dict[str, Any] = {"entity_key": "t568.Comment", "document_id": uuid.uuid4()}
    await emit_event(
        admin,
        tenant_id=tenant_id,
        event_type="t568.Person.updated",
        payload={"kind": "list"},
        **(about if names == "another record" else {}),
    )
    await dispatch_batch(admin, tenant_ids=[tenant_id])
    handlers = EventHandlerRegistry()

    async def refuse(event: WorkerEvent, ctx: HandlerContext) -> None:
        raise RuntimeError("cannot write to old-568@example.com")

    handlers.register(EventHandlerSpec("t568.Person.updated", max_attempts=1), refuse)
    try:
        msg_id, body = await _only_msg(seed, "events")
        await _process_msg(worker, engine_pool, "events", msg_id, body, handlers, JobRegistry())
        [letter] = await seed.dead_letters(tenant_id)
        assert "old-568@example.com" in letter["last_error"]
        async with admin.transaction():
            await forget_copies(admin, tenant_id=tenant_id, records={"t568.Person": [uuid.uuid4()]})
        [letter] = await seed.dead_letters(tenant_id)
        assert letter["last_error"] == ERROR_REMOVED
    finally:
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)


@pytest.mark.parametrize("transaction", [True, False])
async def test_the_error_of_a_job_that_overlaps_an_anonymization_is_not_kept(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, stored: StoredEvent, transaction: bool
) -> None:
    """Its letter is filed after the anonymization, which cannot empty it any more."""

    @job(name="t568.overlaps", retries=0, transaction=transaction, registry=stored.jobs)
    async def overlaps(ctx: HandlerContext | DetachedContext) -> None:
        await stored.anonymize()
        raise RuntimeError("somebody@example.com is not reachable")

    await enqueue_job(
        worker, queue="default", handler="t568.overlaps", tenant_id=stored.tenant_id, payload={}
    )
    msg_id, body = await _only_msg(stored.seed, "default")
    await _process_msg(worker, engine_pool, "default", msg_id, body, stored.handlers, stored.jobs)
    [letter] = await stored.seed.dead_letters(stored.tenant_id)
    assert letter["last_error"] == ERROR_REMOVED


async def test_the_error_of_a_job_goes_with_every_anonymization(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, stored: StoredEvent
) -> None:
    """Nobody can tell which records it quotes."""

    @job(name="t568.quotes", retries=0, registry=stored.jobs)
    async def quotes(ctx: HandlerContext) -> None:
        raise RuntimeError("somebody@example.com is not reachable")

    await enqueue_job(
        worker, queue="default", handler="t568.quotes", tenant_id=stored.tenant_id, payload={}
    )
    msg_id, body = await _only_msg(stored.seed, "default")
    await _process_msg(worker, engine_pool, "default", msg_id, body, stored.handlers, stored.jobs)
    await stored.anonymize()
    [letter] = await stored.seed.dead_letters(stored.tenant_id)
    assert letter["last_error"] == ERROR_REMOVED


@pytest.mark.parametrize("kind", ["event", "job"])
async def test_coming_back_later_is_no_attempt(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    kind: str,
) -> None:
    """Something is in the way; that says nothing about the work (issue #477)."""
    tenant_id, event_id = seed.new_tenant(), uuid.uuid4()
    seen: list[int] = []
    handlers, jobs = EventHandlerRegistry(), JobRegistry()

    async def not_yet(event: WorkerEvent, ctx: HandlerContext) -> None:
        seen.append(event.attempts)
        await _leave_a_trace(ctx)
        raise TryLaterError(600)

    @job(name="t477.not_yet", retries=0, registry=jobs)
    async def job_not_yet(ctx: HandlerContext) -> None:
        await not_yet(WorkerEvent(event_id, tenant_id, "", None, None, {}), ctx)

    handlers.register(EventHandlerSpec(event_type="t477.asked", max_attempts=1), not_yet)
    if kind == "event":
        body = _event_body(tenant_id, event_id, "t477.asked")
    else:
        body = {"handler": "t477.not_yet", "tenant_id": str(tenant_id), "event_id": str(event_id)}
    await seed.send_event_body(worker, body)
    for _ in range(3):  # more often than either may be tried
        msg_id, body = await _only_msg(seed, "events")
        await _process_msg(worker, engine_pool, "events", msg_id, body, handlers, jobs)
        assert not body.get("attempts")
    assert seen == [0, 0, 0]
    assert await seed.dead_letters(tenant_id) == []
    assert await seed.traces(tenant_id) == 0
    msg_id, _body_left = await _only_msg(seed, "events")
    assert await admin.fetchval(
        "SELECT vt > now() + interval '5 minutes' FROM queue.q_events WHERE msg_id = $1", msg_id
    )


async def test_exhausted_handler_goes_to_dead_letter(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """Attempts stop after max_attempts; the error is kept for triage."""
    tenant_id = seed.new_tenant()
    event_id = uuid.uuid4()
    calls: list[str] = []
    handlers = EventHandlerRegistry()
    handler_name = _register_flaky(handlers, calls, fail_times=99)
    jobs = JobRegistry()
    first_body = _event_body(tenant_id, event_id, "t.Order.submitted")
    first_id = await seed.send_event_body(worker, first_body)

    # Six attempts total (max_attempts=6): the first plus five retries.
    await _process_msg(worker, engine_pool, "events", first_id, first_body, handlers, jobs)
    for _ in range(5):
        retry_id, retry_body = await _only_msg(seed, "events")
        await _process_msg(worker, engine_pool, "events", retry_id, retry_body, handlers, jobs)

    assert len([c for c in calls if c == "fail"]) == 6
    assert [c for c in calls if c.startswith("ran:")] == []
    assert await seed.table_bodies("events") == []
    dead = await seed.dead_letters(tenant_id)
    assert len(dead) == 1
    assert dead[0]["handler"] == handler_name
    assert dead[0]["event_id"] == event_id
    assert dead[0]["attempts"] == 6
    assert "RuntimeError: boom" in dead[0]["last_error"]


async def test_tenant_context_is_restored_per_message(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """Handlers run under the engine role on a connection scoped to the message's tenant."""
    seen: list[tuple[str, str]] = []
    handlers = EventHandlerRegistry()

    async def check(event: WorkerEvent, ctx: HandlerContext) -> None:
        setting = ctx.connection.tenant_id
        seen.append((str(ctx.tenant_id), str(setting)))

    handlers.register(
        EventHandlerSpec(event_type="t.Ping", max_attempts=1, base_delay_seconds=0.0),
        check,
    )
    jobs = JobRegistry()

    tenants = [seed.new_tenant() for _ in range(2)]
    sent: list[tuple[int, dict[str, Any]]] = []
    for tenant_id in tenants:
        body = _event_body(tenant_id, uuid.uuid4(), "t.Ping")
        sent.append((await seed.send_event_body(worker, body), body))
    for msg_id, body in sent:
        await _process_msg(worker, engine_pool, "events", msg_id, body, handlers, jobs)

    assert sorted(seen) == sorted((str(t), str(t)) for t in tenants)


async def test_unknown_event_type_is_archived(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """An event nobody handles is archived, never dead-lettered."""
    tenant_id = seed.new_tenant()
    lonely_body = _event_body(tenant_id, uuid.uuid4(), "t.NobodyListens")
    lonely_id = await seed.send_event_body(worker, lonely_body)

    await _process_msg(
        worker,
        engine_pool,
        "events",
        lonely_id,
        lonely_body,
        EventHandlerRegistry(),
        JobRegistry(),
    )

    assert await seed.table_bodies("events") == []
    assert await seed.dead_letters(tenant_id) == []
    assert await seed.delivery_rows(tenant_id, "anything") == []


async def test_malformed_body_is_archived_not_retried(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """A poison message without tenant/event keys cannot loop forever."""
    tenant_id = seed.new_tenant()
    bad_body: dict[str, Any] = {
        "tenant_id": str(tenant_id),
        "no_event_type": True,
    }
    bad_id = await job_queue.send(worker, "events", bad_body)
    assert isinstance(bad_id, int)

    await _process_msg(
        worker,
        engine_pool,
        "events",
        bad_id,
        bad_body,
        EventHandlerRegistry(),
        JobRegistry(),
    )

    assert await seed.table_bodies("events") == []
    assert await seed.dead_letters(tenant_id) == []


async def test_job_success_claims_delivery_and_skips_redelivery(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """A ``@job`` runs in the tenant context and dedupes on redelivery."""
    tenant_id = seed.new_tenant()
    event_id = uuid.uuid4()
    calls: list[str] = []
    jobs = JobRegistry()

    @job(
        name="t.reconcile",
        queue="default",
        retries=2,
        base_delay_seconds=0.0,
        registry=jobs,
    )
    async def reconcile(ctx: HandlerContext, warehouse_id: str) -> None:
        setting = ctx.connection.tenant_id
        calls.append(f"{warehouse_id}:{ctx.tenant_id}:{setting}")

    reconcile_id = await enqueue_job(
        worker,
        queue="default",
        handler="t.reconcile",
        tenant_id=tenant_id,
        payload={"args": [], "kwargs": {"warehouse_id": "w-1"}},
        event_id=event_id,
    )
    reconcile_body = (await _only_msg(seed, "default"))[1]

    await _process_msg(
        worker,
        engine_pool,
        "default",
        reconcile_id,
        reconcile_body,
        EventHandlerRegistry(),
        jobs,
    )
    assert calls == [f"w-1:{tenant_id}:{tenant_id}"]
    assert await seed.table_bodies("default") == []

    # Same event_id redelivered: claim-skipped, no second side effect.
    redeliver_id = await enqueue_job(
        worker,
        queue="default",
        handler="t.reconcile",
        tenant_id=tenant_id,
        payload={"args": [], "kwargs": {"warehouse_id": "w-1"}},
        event_id=event_id,
    )
    redeliver_body = (await _only_msg(seed, "default"))[1]
    await _process_msg(
        worker,
        engine_pool,
        "default",
        redeliver_id,
        redeliver_body,
        EventHandlerRegistry(),
        jobs,
    )
    assert calls == [f"w-1:{tenant_id}:{tenant_id}"]


async def test_a_detached_job_holds_no_connection_and_skips_a_finished_delivery(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """``transaction=False``: no open transaction while waiting, short ones on demand."""
    tenant_id = seed.new_tenant()
    event_id = uuid.uuid4()
    calls: list[tuple[int, UUID]] = []
    jobs = JobRegistry()

    @job(name="t.fetch", queue="default", retries=0, transaction=False, registry=jobs)
    async def fetch(ctx: DetachedContext, page: str) -> None:
        assert page == "p-1"
        held = engine_pool.get_size() - engine_pool.get_idle_size()
        async with ctx.transaction() as tx:
            assert tx.connection.is_in_transaction()
            calls.append((held, tx.connection.tenant_id))

    for _ in range(2):  # delivered twice
        message_id = await enqueue_job(
            worker,
            queue="default",
            handler="t.fetch",
            tenant_id=tenant_id,
            payload={"kwargs": {"page": "p-1"}},
            event_id=event_id,
        )
        body = (await _only_msg(seed, "default"))[1]
        await _process_msg(
            worker, engine_pool, "default", message_id, body, EventHandlerRegistry(), jobs
        )

    assert calls == [(0, tenant_id)]
    (delivery,) = await seed.delivery_rows(tenant_id, "t.fetch")
    assert delivery["finished_at"] is not None


async def test_a_failing_detached_job_is_retried(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """A failure leaves no delivery behind, so the retry runs."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t.down", queue="default", retries=1, transaction=False, registry=jobs)
    async def down(_ctx: DetachedContext) -> None:
        raise ConnectionError("no answer")

    message_id = await enqueue_job(
        worker,
        queue="default",
        handler="t.down",
        tenant_id=tenant_id,
        payload={},
        event_id=uuid.uuid4(),
    )
    body = (await _only_msg(seed, "default"))[1]
    await _process_msg(
        worker, engine_pool, "default", message_id, body, EventHandlerRegistry(), jobs
    )

    assert (await _only_msg(seed, "default"))[1]["attempts"] == 1
    assert await seed.delivery_rows(tenant_id, "t.down") == []


async def test_job_exhaustion_files_dead_letter(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """A ``@job`` with no retries left lands in the dead letter with context."""
    tenant_id = seed.new_tenant()
    event_id = uuid.uuid4()
    jobs = JobRegistry()

    @job(name="t.badjob", queue="default", retries=0, registry=jobs)
    async def badjob(ctx: HandlerContext) -> None:
        raise ValueError("bad input")

    badjob_id = await enqueue_job(
        worker,
        queue="default",
        handler="t.badjob",
        tenant_id=tenant_id,
        payload={},
        event_id=event_id,
    )
    badjob_body = (await _only_msg(seed, "default"))[1]

    await _process_msg(
        worker,
        engine_pool,
        "default",
        badjob_id,
        badjob_body,
        EventHandlerRegistry(),
        jobs,
    )

    assert await seed.table_bodies("default") == []
    dead = await seed.dead_letters(tenant_id)
    assert len(dead) == 1
    assert dead[0]["handler"] == "t.badjob"
    assert dead[0]["event_id"] == event_id
    assert dead[0]["attempts"] == 1
    assert "ValueError: bad input" in dead[0]["last_error"]


@pytest.mark.parametrize("with_event_id", [True, False])
async def test_a_job_that_swallows_a_database_error_is_retried(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    *,
    with_event_id: bool,
) -> None:
    """Postgres answers its commit with a rollback, not with an error (issue #418)."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t418.swallow", retries=1, base_delay_seconds=0.0, registry=jobs)
    async def swallow(ctx: HandlerContext) -> None:
        with contextlib.suppress(asyncpg.DivisionByZeroError):
            await ctx.connection.fetchval("SELECT 1 / 0")

    msg_id = await enqueue_job(
        worker,
        queue="default",
        handler="t418.swallow",
        tenant_id=tenant_id,
        event_id=uuid.uuid4() if with_event_id else None,
    )
    body = (await _only_msg(seed, "default"))[1]
    await _process_msg(worker, engine_pool, "default", msg_id, body, EventHandlerRegistry(), jobs)

    # Without an event id nothing after the handler touches the database, so
    # only the check of the commit itself notices.
    assert [each["attempts"] for each in await seed.table_bodies("default")] == [1]


async def test_unknown_job_is_archived(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """A job name from an undeployed module is archived, never retried."""
    tenant_id = seed.new_tenant()
    ghost_id = await enqueue_job(
        worker,
        queue="default",
        handler="t.not_deployed",
        tenant_id=tenant_id,
        payload={},
        event_id=uuid.uuid4(),
    )
    ghost_body = (await _only_msg(seed, "default"))[1]

    await _process_msg(
        worker,
        engine_pool,
        "default",
        ghost_id,
        ghost_body,
        EventHandlerRegistry(),
        JobRegistry(),
    )

    assert await seed.table_bodies("default") == []
    assert await seed.dead_letters(tenant_id) == []


async def test_handler_timeout_retries_with_timeout_error(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
) -> None:
    """A hung handler is cancelled and requeued (attempts advance)."""
    tenant_id = seed.new_tenant()
    handlers = EventHandlerRegistry()

    async def hung(event: WorkerEvent, ctx: HandlerContext) -> None:
        await asyncio.sleep(30)

    handlers.register(
        EventHandlerSpec(
            event_type="t.Hung", max_attempts=2, base_delay_seconds=0.0, timeout_seconds=1.0
        ),
        hung,
    )
    hung_body = _event_body(tenant_id, uuid.uuid4(), "t.Hung")
    hung_id = await seed.send_event_body(worker, hung_body)

    await _process_msg(worker, engine_pool, "events", hung_id, hung_body, handlers, JobRegistry())

    handler_name = f"{hung.__module__}.{hung.__qualname__}"
    requeued = await seed.table_bodies("events")
    assert len(requeued) == 1
    assert requeued[0]["attempts"] == {handler_name: 1}
    assert await seed.delivery_rows(tenant_id, handler_name) == []


async def test_scheduler_tick_enqueues_once_per_tenant(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    seed: RunnerSeed,
) -> None:
    """A due schedule fans out one deterministic job per tenant, then stops."""
    tenant_id = await seed.make_real_tenant()
    jobs = JobRegistry()
    schedules = ScheduleRegistry()

    @scheduled("* * * * *", name="t.every_minute", registry=jobs, schedule_registry=schedules)
    async def every_minute(ctx: HandlerContext) -> None:
        return None

    now = datetime(2026, 10, 30, 12, 0, 0, tzinfo=UTC)

    first = await run_tick(worker, schedules, now=now, tenant_ids=[tenant_id])
    assert first.enqueued == 1
    assert first.schedules == ("t.every_minute",)

    bodies = await seed.table_bodies("default")
    assert len(bodies) == 1
    assert bodies[0]["handler"] == "t.every_minute"
    assert bodies[0]["tenant_id"] == str(tenant_id)
    state = await admin.fetchrow(
        "SELECT last_enqueued_at FROM events.schedule_state"
        " WHERE schedule = 't.every_minute' AND tenant_id = $1",
        tenant_id,
    )
    assert state is not None
    assert bodies[0]["event_id"] == str(
        scheduled_tick_id("t.every_minute", tenant_id, state["last_enqueued_at"])
    )

    # Same tick again: state says this fire time already went out.
    second = await run_tick(worker, schedules, now=now, tenant_ids=[tenant_id])
    assert second.enqueued == 0
    assert second.schedules == ()
    assert len(await seed.table_bodies("default")) == 1


async def test_a_tenant_keeps_the_scheduled_jobs_of_a_module_it_switched_off(
    admin: asyncpg.Connection, worker: asyncpg.Connection, seed: RunnerSeed
) -> None:
    """Such a job deletes files that are due, also when nobody uses the module now."""
    tenant_id = await seed.make_real_tenant()
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 't', 'disabled')",
        tenant_id,
    )
    jobs, schedules = JobRegistry(), ScheduleRegistry()

    @scheduled("* * * * *", name="t.clean_up", registry=jobs, schedule_registry=schedules)
    async def clean_up(ctx: HandlerContext) -> None:
        return None

    try:
        now = datetime(2026, 10, 30, 12, 0, 0, tzinfo=UTC)
        tick = await run_tick(worker, schedules, now=now, tenant_ids=[tenant_id])
        assert tick.enqueued == 1
    finally:
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)


# -- a consumer outlives every CancelledError nobody asked for (issue #399) ----------


@pytest_asyncio.fixture
async def private_queue(admin: asyncpg.Connection) -> AsyncIterator[str]:
    async with _created_queue(admin) as name:
        yield name


@contextlib.asynccontextmanager
async def _created_queue(admin: asyncpg.Connection) -> AsyncIterator[str]:
    """A queue only this test reads, so a real consumer can run on it."""
    name = f"t399_{uuid.uuid4().hex[:12]}"
    await job_queue.create_queue(admin, name)
    try:
        yield name
    finally:
        await admin.execute(f"DROP TABLE queue.q_{name}, queue.a_{name}")
        await admin.execute("DELETE FROM queue.queues WHERE name = $1", name)


async def _queued(admin: asyncpg.Connection, queue: str) -> list[tuple[dict[str, Any], bool]]:
    """``(body, visible)`` of the messages still on the private queue."""
    rows = await admin.fetch(
        f"SELECT message, vt <= clock_timestamp() AS visible FROM queue.q_{queue} ORDER BY msg_id"
    )
    return [(_body(row), row["visible"]) for row in rows]


@contextlib.asynccontextmanager
async def _consuming(
    queue: str,
    engine_pool: asyncpg.Pool,
    *,
    jobs: JobRegistry,
    handlers: EventHandlerRegistry | None = None,
    stop: asyncio.Event | None = None,
    lease_seconds: int = 60,
) -> AsyncIterator[asyncio.Task[None]]:
    """A running consumer of ``queue``; on exit it is stopped and must still be alive."""
    stop = stop or asyncio.Event()
    async with asyncpg.create_pool(WORKER_DSN, min_size=1, max_size=1) as worker_pool:
        with acting_as(Component.WORKER):
            consumer = asyncio.create_task(
                consume_queue(
                    worker_pool,
                    engine_pool,
                    queue=queue,
                    handlers=handlers or EventHandlerRegistry(),
                    jobs=jobs,
                    visibility_timeout_seconds=lease_seconds,
                    stop_event=stop,
                )
            )
        try:
            yield consumer
            stop.set()
            async with asyncio.timeout(PATIENCE):
                await consumer
        finally:
            consumer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await consumer


async def _until(consumer: asyncio.Task[None], reached: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(PATIENCE):
        while not await reached():
            assert not consumer.done(), "the consumer ended"
            await asyncio.sleep(0.02)


async def _raise_it() -> None:
    raise asyncio.CancelledError


async def _await_a_cancelled_task() -> None:
    task = asyncio.create_task(asyncio.sleep(10))
    task.cancel()
    await task


async def _cancel_the_current_task() -> None:
    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    await asyncio.sleep(0)


#: A retry this far off stays queued for the test to look at.
_MUCH_LATER = 1_000_000.0


def _register_straying(
    kind: str,
    stray: Callable[[], Awaitable[None]],
    *,
    jobs: JobRegistry,
    handlers: EventHandlerRegistry,
    tenant_id: UUID,
    max_attempts: int,
) -> tuple[str, dict[str, Any]]:
    """A handler that only strays, and a message for it: ``(handler name, body)``."""
    if kind == "job":

        @job(
            name="t399.stray",
            retries=max_attempts - 1,
            base_delay_seconds=_MUCH_LATER,
            max_delay_seconds=_MUCH_LATER,
            registry=jobs,
        )
        async def straying_job(ctx: HandlerContext) -> None:
            await stray()

        body = {"handler": "t399.stray", "tenant_id": str(tenant_id), "attempts": 0}
        return "t399.stray", {**body, "event_id": str(uuid.uuid4())}

    async def straying_event(event: WorkerEvent, ctx: HandlerContext) -> None:
        await stray()

    spec = EventHandlerSpec(
        event_type="t.Stray",
        max_attempts=max_attempts,
        base_delay_seconds=_MUCH_LATER,
        max_delay_seconds=_MUCH_LATER,
    )
    handlers.register(spec, straying_event)
    name = f"{straying_event.__module__}.{straying_event.__qualname__}"
    return name, _event_body(tenant_id, uuid.uuid4(), "t.Stray")


@pytest.mark.parametrize("kind", ["job", "event"])
@pytest.mark.parametrize(
    "stray",
    [_raise_it, _await_a_cancelled_task, _cancel_the_current_task],
    ids=["raised", "awaited-task", "own-task"],
)
async def test_a_stray_cancelled_error_is_retried_and_the_consumer_carries_on(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    kind: str,
    stray: Callable[[], Awaitable[None]],
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    handlers = EventHandlerRegistry()
    ran: list[str] = []

    @job(name="t399.next", registry=jobs)
    async def following(ctx: HandlerContext) -> None:
        ran.append("next")

    handler_name, body = _register_straying(
        kind, stray, jobs=jobs, handlers=handlers, tenant_id=tenant_id, max_attempts=2
    )
    await job_queue.send(admin, private_queue, body)
    await enqueue_job(admin, queue=private_queue, handler="t399.next", tenant_id=tenant_id)

    async def only_the_retry_left() -> bool:
        return bool(ran) and len(await _queued(admin, private_queue)) == 1

    async with _consuming(private_queue, engine_pool, jobs=jobs, handlers=handlers) as consumer:
        await _until(consumer, only_the_retry_left)

    ((retry, visible),) = await _queued(admin, private_queue)
    assert retry["attempts"] == (1 if kind == "job" else {handler_name: 1})
    assert not visible
    assert await seed.delivery_rows(tenant_id, handler_name) == []


@pytest.mark.parametrize("kind", ["job", "event"])
async def test_a_stray_cancelled_error_on_the_last_attempt_is_dead_lettered(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, seed: RunnerSeed, kind: str
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    handlers = EventHandlerRegistry()
    handler_name, body = _register_straying(
        kind, _raise_it, jobs=jobs, handlers=handlers, tenant_id=tenant_id, max_attempts=1
    )
    msg_id = await job_queue.send(worker, "default", body)

    await _process_msg(worker, engine_pool, "default", msg_id, body, handlers, jobs)

    (letter,) = await seed.dead_letters(tenant_id)
    assert (letter["handler"], letter["attempts"]) == (handler_name, 1)
    assert letter["last_error"].startswith("CancelledError")
    assert await seed.table_msgs("default") == []


async def test_a_cancel_request_a_handler_leaves_behind_does_not_reach_the_consumer(
    admin: asyncpg.Connection, engine_pool: asyncpg.Pool, private_queue: str, seed: RunnerSeed
) -> None:
    """A hand-rolled timeout that never calls ``uncancel()`` keeps the task "cancelling"."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    ran: list[str] = []

    @job(name="t399.leaks", registry=jobs)
    async def leaks(ctx: HandlerContext, tag: str) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await _cancel_the_current_task()
        ran.append(tag)

    for tag in ("first", "second"):
        await enqueue_job(
            admin,
            queue=private_queue,
            handler="t399.leaks",
            tenant_id=tenant_id,
            payload={"kwargs": {"tag": tag}},
        )

    async def drained() -> bool:
        return not await _queued(admin, private_queue)

    async with _consuming(private_queue, engine_pool, jobs=jobs) as consumer:
        await _until(consumer, drained)

    assert ran == ["first", "second"]


@pytest.mark.parametrize("operation", ["read", "archive"])
async def test_a_stray_cancelled_error_outside_a_handler_does_not_end_the_consumer(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    ran: list[str] = []
    real = getattr(job_queue, operation)
    calls = 0

    async def cancelled_once(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise asyncio.CancelledError
        return await real(*args, **kwargs)

    monkeypatch.setattr(job_queue, operation, cancelled_once)

    @job(name="t399.plain", registry=jobs)
    async def plain(ctx: HandlerContext, tag: str) -> None:
        ran.append(tag)

    for tag in ("first", "second"):
        await enqueue_job(
            admin,
            queue=private_queue,
            handler="t399.plain",
            tenant_id=tenant_id,
            payload={"kwargs": {"tag": tag}},
        )

    async def second_ran() -> bool:
        return "second" in ran

    async with _consuming(private_queue, engine_pool, jobs=jobs) as consumer:
        await _until(consumer, second_ran)

    assert ran == ["first", "second"]


async def test_a_failed_release_does_not_stop_the_consumer_from_stopping_cleanly(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    stop = asyncio.Event()

    async def unreachable(*args: Any, **kwargs: Any) -> int:
        raise OSError("connection lost")

    monkeypatch.setattr(job_queue, "release", unreachable)

    @job(name="t399.stops", registry=jobs)
    async def stops(ctx: HandlerContext, tag: str) -> None:
        stop.set()

    for tag in ("first", "second"):
        await enqueue_job(
            admin,
            queue=private_queue,
            handler="t399.stops",
            tenant_id=tenant_id,
            payload={"kwargs": {"tag": tag}},
        )

    async with _consuming(private_queue, engine_pool, jobs=jobs, stop=stop) as consumer:
        async with asyncio.timeout(PATIENCE):
            await consumer

    # Left to its lease, as before there was a release.
    ((left, visible),) = await _queued(admin, private_queue)
    assert (left["payload"]["kwargs"]["tag"], visible) == ("second", False)


async def test_a_job_whose_commit_outlasts_the_shutdown_is_archived(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without an event id nothing else would keep the job from running again."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    committing, proceed = asyncio.Event(), asyncio.Event()
    commit = asyncpg.transaction.Transaction.commit

    async def slow_commit(transaction: asyncpg.transaction.Transaction) -> None:
        committing.set()
        await proceed.wait()
        await commit(transaction)

    monkeypatch.setattr(asyncpg.transaction.Transaction, "commit", slow_commit)

    @job(name="t409.once", registry=jobs)
    async def once(ctx: HandlerContext) -> None:
        await insert(
            ctx.connection,
            Table("events.schedule_state", columns=("last_enqueued_at",), key=("schedule",)),
            {"schedule": "t409", "last_enqueued_at": NOW},
            tenant_id=ctx.tenant_id,
        )

    for _ in range(2):
        await enqueue_job(admin, queue=private_queue, handler="t409.once", tenant_id=tenant_id)
    consumer = asyncio.create_task(
        consume_queue(
            engine_pool,
            engine_pool,
            queue=private_queue,
            handlers=EventHandlerRegistry(),
            jobs=jobs,
            stop_event=asyncio.Event(),
        )
    )
    async with asyncio.timeout(PATIENCE):
        await committing.wait()
    consumer.cancel()
    await asyncio.wait({consumer}, timeout=0.1)
    assert not consumer.done()
    proceed.set()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(PATIENCE):
            await consumer

    saved = await admin.fetchval(
        "SELECT count(*) FROM events.schedule_state WHERE tenant_id = $1", tenant_id
    )
    assert saved == 1
    # The committed job is gone; the one behind it never started and is free.
    [(_, visible)] = await _queued(admin, private_queue)
    assert visible


async def test_a_job_out_of_attempts_is_dead_lettered_from_any_queue(
    admin: asyncpg.Connection, engine_pool: asyncpg.Pool, private_queue: str, seed: RunnerSeed
) -> None:
    """``WORKER_QUEUES`` takes any queue, so the dead letters do too (issue #403)."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t403.fails", retries=0, registry=jobs)
    async def fails(ctx: HandlerContext) -> None:
        raise ValueError("bad input")

    async def filed() -> bool:
        return bool(await seed.dead_letters(tenant_id))

    await enqueue_job(admin, queue=private_queue, handler="t403.fails", tenant_id=tenant_id)
    async with _consuming(private_queue, engine_pool, jobs=jobs) as consumer:
        await _until(consumer, filed)

    (letter,) = await seed.dead_letters(tenant_id)
    assert (letter["queue"], letter["last_error"]) == (private_queue, "ValueError: bad input")
    assert await _queued(admin, private_queue) == []


async def _let_the_leases_run_out(admin: asyncpg.Connection, queue: str) -> None:
    await admin.execute(f"UPDATE queue.q_{queue} SET vt = clock_timestamp() - interval '1 hour'")


async def test_a_message_another_worker_took_over_is_not_started(
    admin: asyncpg.Connection, engine_pool: asyncpg.Pool, private_queue: str, seed: RunnerSeed
) -> None:
    """The first job of a batch outlives the lease of the second."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    ran: list[str] = []

    async def send(tag: str) -> int:
        payload = {"kwargs": {"tag": tag}}
        return await enqueue_job(
            admin, queue=private_queue, handler="t403.slow", tenant_id=tenant_id, payload=payload
        )

    @job(name="t403.slow", registry=jobs)
    async def slow(ctx: HandlerContext, tag: str) -> None:
        ran.append(tag)
        if tag == "first":
            with acting_as(Component.WORKER):
                await _let_the_leases_run_out(admin, private_queue)
                taken = await job_queue.read(admin, private_queue, vt=3600, qty=10)
                assert [message.msg_id for message in taken] == sent
                await send("third")

    sent = [await send("first"), await send("second")]

    async def third_ran() -> bool:
        return "third" in ran

    async with _consuming(private_queue, engine_pool, jobs=jobs) as consumer:
        await _until(consumer, third_ran)

    assert ran == ["first", "third"]
    # Left to the worker that has it now.
    ((left, visible),) = await _queued(admin, private_queue)
    assert (left["payload"]["kwargs"]["tag"], visible) == ("second", False)


@pytest.mark.parametrize("kind", ["job", "event"])
async def test_the_lease_is_renewed_while_a_handler_runs(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Also after a renewal that failed."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    handlers = EventHandlerRegistry()
    running, finish = asyncio.Event(), asyncio.Event()

    async def wait_for_the_test() -> None:
        running.set()
        await finish.wait()

    _, body = _register_straying(
        kind,
        wait_for_the_test,
        jobs=jobs,
        handlers=handlers,
        tenant_id=tenant_id,
        max_attempts=1,
    )
    await job_queue.send(admin, private_queue, body)

    extend, calls = job_queue.extend, 0

    async def fail_the_first_renewal(*args: Any, **kwargs: Any) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:  # the first call is the check before the start
            raise OSError("the database is away")
        return await extend(*args, **kwargs)

    monkeypatch.setattr(job_queue, "extend", fail_the_first_renewal)

    async def leased_again() -> bool:
        return [visible for _, visible in await _queued(admin, private_queue)] == [False]

    async def archived() -> bool:
        return await _queued(admin, private_queue) == []

    async with _consuming(
        private_queue, engine_pool, jobs=jobs, handlers=handlers, lease_seconds=2
    ) as consumer:
        async with asyncio.timeout(PATIENCE):
            await running.wait()
        for _ in range(2):
            await _let_the_leases_run_out(admin, private_queue)
            await _until(consumer, leased_again)
        finish.set()
        await _until(consumer, archived)

    assert await seed.dead_letters(tenant_id) == []


async def _cut_the_queue_connection(admin: asyncpg.Connection, queue: str) -> None:
    cut = await admin.fetch(
        "SELECT pg_terminate_backend(pid, 5000) AS gone FROM pg_stat_activity"
        " WHERE pid <> pg_backend_pid() AND query LIKE '%' || $1 || '%'",
        f"q_{queue}",
    )
    assert [row["gone"] for row in cut] == [True]


async def test_a_lost_queue_connection_costs_neither_the_lease_nor_the_outcome(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    caplog: pytest.LogCaptureFixture,
) -> None:
    jobs = JobRegistry()
    running, finish = asyncio.Event(), asyncio.Event()
    runs: list[str] = []

    @job(name="t403.long", transaction=False, retries=0, registry=jobs)
    async def long(ctx: DetachedContext) -> None:
        runs.append("run")
        running.set()
        await finish.wait()

    await enqueue_job(admin, queue=private_queue, handler="t403.long", tenant_id=seed.new_tenant())

    async def leased_again() -> bool:
        return [visible for _, visible in await _queued(admin, private_queue)] == [False]

    async def archived() -> bool:
        return await _queued(admin, private_queue) == []

    async with _consuming(private_queue, engine_pool, jobs=jobs, lease_seconds=6) as consumer:
        async with asyncio.timeout(PATIENCE):
            await running.wait()
        await _cut_the_queue_connection(admin, private_queue)
        await _let_the_leases_run_out(admin, private_queue)
        await _until(consumer, leased_again)
        with acting_as(Component.WORKER):  # a second worker gets nothing
            assert await job_queue.read(admin, private_queue, vt=60, qty=10) == []
        await _cut_the_queue_connection(admin, private_queue)
        finish.set()
        await _until(consumer, archived)

    assert runs == ["run"]
    assert "runner bug" not in caplog.text


async def test_a_queue_connection_that_never_answers_is_replaced(
    admin: asyncpg.Connection,
) -> None:
    tried: list[int] = []

    async def step(connection: asyncpg.Connection) -> int:
        tried.append(connection.get_server_pid())
        if len(tried) == 1:
            await connection.execute("SELECT pg_sleep(600)")
        return len(tried)

    async with asyncpg.create_pool(WORKER_DSN, min_size=1, max_size=1) as pool:
        connection = QueueConnection(await pool.acquire(), pool=pool, step_seconds=3)
        try:
            async with asyncio.timeout(PATIENCE):
                assert await connection.run(step) == 2
        finally:
            await pool.release(connection.current)
            # Postgres does not notice that nobody waits for the answer. The query would
            # go on, and every CREATE INDEX CONCURRENTLY of a later test waits for it.
            assert await admin.fetchval("SELECT pg_terminate_backend($1, 10000)", tried[0])

    assert len(set(tried)) == 2


@pytest.mark.parametrize("ending", ["dead", "retry", "success"])
async def test_only_a_success_counts_once_another_worker_has_the_message(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    ending: str,
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    done = asyncio.Event()

    @job(name="t403.overtaken", retries=1 if ending == "retry" else 0, registry=jobs)
    async def overtaken(ctx: HandlerContext) -> None:
        with acting_as(Component.WORKER):
            await _let_the_leases_run_out(admin, private_queue)
            assert len(await job_queue.read(admin, private_queue, vt=3600, qty=1)) == 1
        done.set()
        if ending != "success":
            raise RuntimeError("too late")

    await enqueue_job(admin, queue=private_queue, handler="t403.overtaken", tenant_id=tenant_id)
    ((body, _),) = await _queued(admin, private_queue)
    async with _consuming(private_queue, engine_pool, jobs=jobs):
        async with asyncio.timeout(PATIENCE):
            await done.wait()

    # After a failure the message is the other worker's, as it claimed it.
    left = [] if ending == "success" else [(body, False)]
    assert await _queued(admin, private_queue) == left
    assert await seed.dead_letters(tenant_id) == []


@pytest.mark.parametrize("kind", ["job", "detached job", "event"])
async def test_a_message_goes_back_uncounted_when_no_connection_is_free(
    admin: asyncpg.Connection,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    monkeypatch.setattr(runner, "ACQUIRE_SECONDS", 0.05)
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    handlers = EventHandlerRegistry()
    ran = asyncio.Event()

    async def waits(_ctx: HandlerContext | DetachedContext) -> None:
        ran.set()

    async def waiting_event(event: WorkerEvent, ctx: HandlerContext) -> None:
        ran.set()

    if kind == "event":
        spec = EventHandlerSpec(event_type="t.Waits", max_attempts=1)
        handlers.register(spec, waiting_event)
        body = _event_body(tenant_id, uuid.uuid4(), "t.Waits")
    else:
        job(name="t403.waits", retries=0, transaction=kind == "job", registry=jobs)(waits)
        # With an event id a detached job looks for its delivery before it starts.
        body = {
            "handler": "t403.waits",
            "tenant_id": str(tenant_id),
            "event_id": str(uuid.uuid4()),
        }

    async def reported() -> bool:
        return "was not started: no database connection within 0.05s" in caplog.text

    async def has_run() -> bool:
        return ran.is_set()

    async with asyncpg.create_pool(
        ENGINE_DSN,
        min_size=1,
        max_size=1,
        statement_cache_size=0,
        connection_class=CheckedConnection,
    ) as full_pool:
        busy = await full_pool.acquire()
        await job_queue.send(admin, private_queue, body)
        async with _consuming(private_queue, full_pool, jobs=jobs, handlers=handlers) as consumer:
            try:
                await _until(consumer, reported)
            finally:
                await full_pool.release(busy)
            await _until(consumer, has_run)

    assert await seed.dead_letters(tenant_id) == []


@pytest.mark.parametrize("retries", [0, 1], ids=["dead", "retry"])
async def test_a_failure_does_not_bring_back_a_message_another_worker_finished(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    retries: int,
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t403.overtaken", retries=retries, registry=jobs)
    async def overtaken(ctx: HandlerContext) -> None:
        with acting_as(Component.WORKER):
            assert await job_queue.archive(admin, private_queue, msg_id)
        raise RuntimeError("too late")

    msg_id = await enqueue_job(
        admin, queue=private_queue, handler="t403.overtaken", tenant_id=tenant_id
    )
    ((body, _),) = await _queued(admin, private_queue)
    await _process_msg(
        worker, engine_pool, private_queue, msg_id, body, EventHandlerRegistry(), jobs
    )

    assert await _queued(admin, private_queue) == []
    assert await seed.dead_letters(tenant_id) == []


async def test_a_full_pool_does_not_forget_the_failure_of_an_earlier_handler(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = seed.new_tenant()
    handlers = EventHandlerRegistry()
    ran: list[str] = []
    full = False

    @contextlib.asynccontextmanager
    async def transaction(**kwargs: Any) -> AsyncIterator[EngineTransaction]:
        if full:
            raise NoFreeConnectionError("no database connection within 30s")
        async with engine_transaction_for_job(**kwargs) as tx:
            yield tx

    monkeypatch.setattr(runner, "engine_transaction_for_job", transaction)

    async def failing(event: WorkerEvent, ctx: HandlerContext) -> None:
        nonlocal full
        ran.append("failing")
        full = True  # for the handler after it
        raise RuntimeError("boom")

    async def patient(event: WorkerEvent, ctx: HandlerContext) -> None:
        ran.append("patient")

    spec = EventHandlerSpec(event_type="t.Two", max_attempts=2, base_delay_seconds=0)
    handlers.register(spec, failing)
    handlers.register(spec, patient)
    await job_queue.send(worker, "events", _event_body(tenant_id, uuid.uuid4(), "t.Two"))

    for _ in range(3):
        full = False
        msg_id, body = await _only_msg(seed, "events")
        await _process_msg(worker, engine_pool, "events", msg_id, body, handlers, JobRegistry())

    # Two attempts, one letter; then the other handler has its turn.
    assert ran == ["failing", "failing", "patient"]
    (letter,) = await seed.dead_letters(tenant_id)
    assert letter["attempts"] == 2
    assert await seed.table_msgs("events") == []


async def test_a_finished_detached_job_does_not_run_again_for_a_full_pool(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    def full(**_kwargs: Any) -> contextlib.AbstractAsyncContextManager[EngineTransaction]:
        raise NoFreeConnectionError("no database connection within 30s")

    @job(name="t403.done", transaction=False, registry=jobs)
    async def done(ctx: DetachedContext) -> None:
        monkeypatch.setattr(runner, "engine_transaction_for_job", full)

    msg_id = await enqueue_job(
        worker, queue="default", handler="t403.done", tenant_id=tenant_id, event_id=uuid.uuid4()
    )
    body = (await _only_msg(seed, "default"))[1]
    await _process_msg(worker, engine_pool, "default", msg_id, body, EventHandlerRegistry(), jobs)

    assert await seed.table_msgs("default") == []


async def test_an_outcome_is_written_again_until_the_database_is_back(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Also after the lease: the work is saved and must not be done again."""
    monkeypatch.setattr(runner, "pauses", lambda: itertools.repeat(0.05))
    jobs = JobRegistry()
    archive, back_at, tries = job_queue.archive, 0.0, 0
    runs: list[str] = []

    async def archive_in_an_outage(connection: Any, *args: Any) -> bool:
        nonlocal tries
        tries += 1
        if time.monotonic() > back_at:
            return await archive(connection, *args)
        connection.terminate()
        raise ConnectionError("the database is away")

    monkeypatch.setattr(job_queue, "archive", archive_in_an_outage)

    @job(name="t403.done", registry=jobs)
    async def done(ctx: HandlerContext) -> None:
        nonlocal back_at
        runs.append("run")
        back_at = time.monotonic() + 2 * lease_seconds

    await enqueue_job(admin, queue=private_queue, handler="t403.done", tenant_id=seed.new_tenant())

    async def settled() -> bool:
        return await _queued(admin, private_queue) == []

    lease_seconds = 1
    async with _consuming(
        private_queue, engine_pool, jobs=jobs, lease_seconds=lease_seconds
    ) as consumer:
        await _until(consumer, settled)

    assert tries > 4  # one step tries twice by itself
    assert runs == ["run"]
    assert caplog.text.count("trying again") == 1
    assert "runner bug" not in caplog.text


async def test_an_abandoned_job_waits_for_each_refusal(
    engine_pool: asyncpg.Pool, seed: RunnerSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that keeps asking would otherwise never let anything else run."""
    ctx = DetachedContext(tenant_id=seed.new_tenant(), event_id=None, engine_pool=engine_pool)
    await ctx.abandon()
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", pause)
    with pytest.raises(HandlerTimeoutError):
        async with ctx.transaction():
            pass

    assert pauses == [REFUSAL_SECONDS]


async def test_a_job_abandoned_while_it_waits_for_a_connection_gets_none(
    seed: RunnerSeed,
) -> None:
    async with asyncpg.create_pool(
        ENGINE_DSN,
        min_size=1,
        max_size=1,
        statement_cache_size=0,
        connection_class=CheckedConnection,
    ) as full_pool:
        ctx = DetachedContext(tenant_id=seed.new_tenant(), event_id=None, engine_pool=full_pool)
        inside = asyncio.Event()

        async def write() -> None:
            async with ctx.transaction():
                inside.set()

        async with full_pool.acquire():
            writing = asyncio.create_task(write())
            await asyncio.sleep(0)  # it asks for a connection
            await ctx.abandon()
        with pytest.raises(HandlerTimeoutError):
            await writing

    assert not inside.is_set()


async def test_a_message_whose_next_attempt_cannot_be_queued_stays_queued(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Archiving it and queueing the next attempt happen together or not at all."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t403.retried", retries=1, registry=jobs)
    async def retried(ctx: HandlerContext) -> None:
        raise RuntimeError("boom")

    msg_id = await enqueue_job(worker, queue="default", handler="t403.retried", tenant_id=tenant_id)
    body = (await _only_msg(seed, "default"))[1]

    async def unreachable(*args: Any, **kwargs: Any) -> int:
        raise OSError("connection lost")

    monkeypatch.setattr(job_queue, "send", unreachable)
    with pytest.raises(OSError, match="connection lost"):
        await _process_msg(
            worker, engine_pool, "default", msg_id, body, EventHandlerRegistry(), jobs
        )

    assert await seed.table_msgs("default") == [(msg_id, body)]


@pytest.mark.parametrize("kind", ["job", "detached job", "event"])
async def test_a_handler_that_ignores_its_timeout_does_not_hold_the_queue(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    monkeypatch.setattr(runner, "CANCEL_SECONDS", 0.01)
    caplog.set_level(logging.INFO, logger=runner.__name__)
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    handlers = EventHandlerRegistry()
    release = asyncio.Event()
    ran: list[str] = []
    refused: list[asyncpg.InterfaceError] = []

    async def keep_running(ctx: HandlerContext | DetachedContext) -> None:
        await _ignore_cancellation_until(release)
        if isinstance(ctx, HandlerContext):
            try:
                await _leave_a_trace(ctx)
            except asyncpg.InterfaceError as exc:
                refused.append(exc)

    if kind == "event":

        async def stubborn_event(event: WorkerEvent, ctx: HandlerContext) -> None:
            await keep_running(ctx)

        spec = EventHandlerSpec(
            event_type="t.Stubborn",
            max_attempts=2,
            timeout_seconds=0.01,
            base_delay_seconds=_MUCH_LATER,
            max_delay_seconds=_MUCH_LATER,
        )
        handlers.register(spec, stubborn_event)
        name = f"{stubborn_event.__module__}.{stubborn_event.__qualname__}"
        body = _event_body(tenant_id, uuid.uuid4(), "t.Stubborn")
    else:
        name = "t403.stubborn"
        job(
            name=name,
            timeout=0.01,
            retries=1,
            base_delay_seconds=_MUCH_LATER,
            max_delay_seconds=_MUCH_LATER,
            transaction=kind == "job",
            registry=jobs,
        )(keep_running)
        body = {"handler": name, "tenant_id": str(tenant_id), "attempts": 0}

    @job(name="t403.next", registry=jobs)
    async def following(ctx: HandlerContext) -> None:
        ran.append("next")

    await job_queue.send(admin, private_queue, body)
    await enqueue_job(admin, queue=private_queue, handler="t403.next", tenant_id=tenant_id)

    async def only_the_retry_left() -> bool:
        return bool(ran) and len(await _queued(admin, private_queue)) == 1

    async def ended() -> bool:
        return "has ended" in caplog.text

    async with _consuming(private_queue, engine_pool, jobs=jobs, handlers=handlers) as consumer:
        try:
            await _until(consumer, only_the_retry_left)
        finally:
            release.set()
        await _until(consumer, ended)

    ((retry, _),) = await _queued(admin, private_queue)
    assert retry["attempts"] == ({name: 1} if kind == "event" else 1)
    (report,) = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert name in report.getMessage()
    assert "still running" in report.getMessage()
    # Its connection is gone, so nothing it does later is saved.
    assert len(refused) == (0 if kind == "detached job" else 1)
    assert await seed.traces(tenant_id) == 0


def _time_out_on_event(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """A handler's timeout comes when the handler sets the event, however slow the machine."""
    reached = asyncio.Event()

    async def time_out(task: asyncio.Task[object], _seconds: float) -> None:
        waiting = asyncio.create_task(reached.wait())
        try:
            await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiting.cancel()
            reached.clear()

    monkeypatch.setattr(runner, "_time_out", time_out)
    return reached


async def _ignore_cancellation_until(release: asyncio.Event) -> None:
    while not release.is_set():
        with contextlib.suppress(asyncio.CancelledError):
            await release.wait()


async def test_abandoned_jobs_leave_the_pool_to_the_other_queues(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    private_queue: str,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """More of them than the pool has connections, each inside a transaction."""
    monkeypatch.setattr(runner, "CANCEL_SECONDS", 0.01)
    inside = _time_out_on_event(monkeypatch)
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    attempts: int = engine_pool.get_max_size() + 1
    release, ran = asyncio.Event(), asyncio.Event()
    refused: list[Exception] = []

    async def write(ctx: DetachedContext) -> None:
        async with ctx.transaction() as tx:
            await _leave_a_trace(tx)

    @job(name="t403.holds", retries=0, transaction=False, registry=jobs)
    async def holds(ctx: DetachedContext) -> None:
        # The commit fails: the connection is closed.
        with contextlib.suppress(asyncpg.InterfaceError):
            async with ctx.transaction():
                inside.set()
                await _ignore_cancellation_until(release)
        try:
            await write(ctx)
        except HandlerTimeoutError as exc:
            refused.append(exc)

    @job(name="t403.good", registry=jobs)
    async def good(ctx: HandlerContext) -> None:
        ran.set()

    async def all_abandoned() -> bool:
        return len(await seed.dead_letters(tenant_id)) == attempts

    async def good_ran() -> bool:
        return ran.is_set()

    async def all_refused() -> bool:
        return len(refused) == attempts

    for _ in range(attempts):
        await enqueue_job(admin, queue=private_queue, handler="t403.holds", tenant_id=tenant_id)
    async with _created_queue(admin) as other_queue:
        await enqueue_job(admin, queue=other_queue, handler="t403.good", tenant_id=tenant_id)
        async with _consuming(private_queue, engine_pool, jobs=jobs) as bad:
            try:
                await _until(bad, all_abandoned)
                async with _consuming(other_queue, engine_pool, jobs=jobs) as consumer:
                    await _until(consumer, good_ran)
            finally:
                release.set()
            await _until(bad, all_refused)

    assert await seed.traces(tenant_id) == 0


@pytest.mark.parametrize("kind", ["job", "detached job", "event"])
async def test_a_handler_left_behind_during_a_query_is_reported_as_timed_out(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Its transaction cannot be rolled back over a connection it is using."""
    monkeypatch.setattr(runner, "CANCEL_SECONDS", 0.2)
    inside = _time_out_on_event(monkeypatch)
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    handlers = EventHandlerRegistry()
    lost = asyncio.Event()
    statement = f"SELECT pg_sleep(600) /* {tenant_id} */"

    async def querying(ctx: HandlerContext) -> None:
        try:
            while True:
                # The savepoint keeps the transaction usable after the cancellation.
                with contextlib.suppress(asyncio.CancelledError):
                    async with ctx.connection.transaction():
                        inside.set()
                        await ctx.connection.fetchval(statement)
        finally:
            lost.set()

    async def querying_detached(ctx: DetachedContext) -> None:
        async with ctx.transaction() as tx:
            await querying(tx)

    async def querying_event(event: WorkerEvent, ctx: HandlerContext) -> None:
        await querying(ctx)

    if kind == "event":
        spec = EventHandlerSpec(event_type="t.Querying", max_attempts=1, timeout_seconds=0.2)
        handlers.register(spec, querying_event)
        body = _event_body(tenant_id, uuid.uuid4(), "t.Querying")
    else:
        in_transaction = kind == "job"
        job(
            name="t403.querying",
            timeout=0.2,
            retries=0,
            transaction=in_transaction,
            registry=jobs,
        )(querying if in_transaction else querying_detached)
        body = {"handler": "t403.querying", "tenant_id": str(tenant_id)}
    msg_id = await job_queue.send(worker, "default", body)
    async with asyncio.timeout(PATIENCE):
        await _process_msg(worker, engine_pool, "default", msg_id, body, handlers, jobs)
        await lost.wait()

    (letter,) = await seed.dead_letters(tenant_id)
    assert letter["last_error"] == "timed out after 0.2s and ignored its cancellation"
    # Postgres would otherwise finish the statement first, and keep its locks.
    async with asyncio.timeout(PATIENCE):
        while await admin.fetchval(  # noqa: ASYNC110 state of Postgres, no event to wait for
            "SELECT count(*) FROM pg_stat_activity WHERE query = $1 AND state = 'active'", statement
        ):
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("on_timeout", ["return", "raise"])
async def test_a_handler_that_hides_its_timeout_has_failed(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, seed: RunnerSeed, on_timeout: str
) -> None:
    """What it did is half done: it must not be committed."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t403.hides", timeout=0.01, retries=0, registry=jobs)
    async def hides(ctx: HandlerContext) -> None:
        # Nothing slow before the wait: the timeout always ends the wait.
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await _leave_a_trace(ctx)
            if on_timeout == "raise":
                raise RuntimeError("something else") from None

    msg_id = await enqueue_job(worker, queue="default", handler="t403.hides", tenant_id=tenant_id)
    body = (await _only_msg(seed, "default"))[1]
    await _process_msg(worker, engine_pool, "default", msg_id, body, EventHandlerRegistry(), jobs)

    (letter,) = await seed.dead_letters(tenant_id)
    assert letter["last_error"] == "timed out after 0.01s"
    assert await seed.traces(tenant_id) == 0


async def _violate_a_constraint(ctx: HandlerContext) -> None:
    await insert(
        ctx.connection,
        TRACES,
        {"schedule": f"Jane Roe {'x' * 300}", "last_enqueued_at": NOW},
        tenant_id=ctx.tenant_id,
    )


async def _pass_a_bad_argument(ctx: HandlerContext) -> None:
    value = "Jane Roe"  # tracebacks show the source
    await ctx.connection.fetchval("SELECT $1::int", value)


async def _repeat_the_error(ctx: HandlerContext) -> None:
    try:
        await _violate_a_constraint(ctx)
    except asyncpg.PostgresError as exc:
        raise RuntimeError(f"could not save: {exc}") from exc


@pytest.mark.parametrize("kind", ["job", "event"])
@pytest.mark.parametrize("fail", [_violate_a_constraint, _pass_a_bad_argument, _repeat_the_error])
async def test_no_row_value_reaches_the_log_or_the_dead_letter(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    caplog: pytest.LogCaptureFixture,
    fail: Callable[[HandlerContext], Awaitable[None]],
    kind: str,
) -> None:
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()
    handlers = EventHandlerRegistry()
    if kind == "job":
        job(name="t403.leaks", retries=0, registry=jobs)(fail)
        body: dict[str, Any] = {"handler": "t403.leaks", "tenant_id": str(tenant_id)}
    else:

        async def leaking_event(event: WorkerEvent, ctx: HandlerContext) -> None:
            await fail(ctx)

        handlers.register(EventHandlerSpec(event_type="t.Leaks", max_attempts=1), leaking_event)
        body = _event_body(tenant_id, uuid.uuid4(), "t.Leaks")
    msg_id = await job_queue.send(worker, "default", body)

    await _process_msg(worker, engine_pool, "default", msg_id, body, handlers, jobs)

    (letter,) = await seed.dead_letters(tenant_id)
    for text in (letter["last_error"], caplog.text):
        assert "[left out]" in text
        assert "Jane" not in text
    assert fail.__name__ in caplog.text  # where it failed


async def test_an_error_text_postgres_cannot_store_is_still_dead_lettered(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, seed: RunnerSeed
) -> None:
    """Otherwise the letter fails, and the message comes back for ever."""
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t403.nul", retries=0, registry=jobs)
    async def nul(ctx: HandlerContext) -> None:
        raise ValueError("bad byte \x00 in the file")

    msg_id = await enqueue_job(worker, queue="default", handler="t403.nul", tenant_id=tenant_id)
    body = (await _only_msg(seed, "default"))[1]
    await _process_msg(worker, engine_pool, "default", msg_id, body, EventHandlerRegistry(), jobs)

    (letter,) = await seed.dead_letters(tenant_id)
    assert letter["last_error"] == "ValueError: bad byte  in the file"
    assert await seed.table_msgs("default") == []


async def test_a_committed_job_is_not_failed_by_its_after_commit_callback(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: RunnerSeed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @contextlib.asynccontextmanager
    async def with_callback(**kwargs: Any) -> AsyncIterator[EngineTransaction]:
        async with engine_transaction_for_job(**kwargs) as tx:
            tx.on_commit(_raise_it)
            yield tx

    monkeypatch.setattr(runner, "engine_transaction_for_job", with_callback)
    tenant_id = seed.new_tenant()
    jobs = JobRegistry()

    @job(name="t403.commits", retries=1, base_delay_seconds=0.0, registry=jobs)
    async def commits(ctx: HandlerContext) -> None:
        await _leave_a_trace(ctx)

    msg_id = await enqueue_job(worker, queue="default", handler="t403.commits", tenant_id=tenant_id)
    body = (await _only_msg(seed, "default"))[1]
    await _process_msg(worker, engine_pool, "default", msg_id, body, EventHandlerRegistry(), jobs)

    assert await seed.traces(tenant_id) == 1
    assert await seed.table_msgs("default") == []  # not queued again
