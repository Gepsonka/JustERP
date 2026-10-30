"""Tests for erp_worker.dispatcher (ARCHITECTURE.md §13.1, §13.3).

Integration tests run against the shared local database (no resets, and
other agents' suites use it concurrently). ``events.outbox`` has no
foreign keys, so tests use random tenant ids; every dispatch passes
``tenant_ids`` so it can only ever take its own rows, and teardown deletes
every row and queue message the test created.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_worker.dispatcher import (
    DEFAULT_QUEUE,
    EVENTS_QUEUE,
    WEBHOOKS_QUEUE,
    DispatcherSettings,
    dispatch_batch,
    route_queue,
    run_forever,
)

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
WORKER_DSN = os.environ.get(
    "WORKER_DATABASE_URL",
    "postgresql://erp_worker:postgres@127.0.0.1:54322/postgres",
)

pytestmark = pytest.mark.db

MANAGED_QUEUES = (EVENTS_QUEUE, DEFAULT_QUEUE)

#: Queue tables the tests may read. Queue names are identifiers and cannot
#: be bound parameters, so dynamic SQL is restricted to this map.
QUEUE_TABLES = {EVENTS_QUEUE: "pgmq.q_events", DEFAULT_QUEUE: "pgmq.q_default"}


def test_route_queue_sends_standard_events_to_events_queue() -> None:
    for kind in ("created", "updated", "submitted", "cancelled", "deleted"):
        assert route_queue(f"sales.SalesOrder.{kind}") == EVENTS_QUEUE
    assert route_queue("sales.SalesOrder.workflow.Approved") == EVENTS_QUEUE


def test_route_queue_sends_custom_events_to_default_queue() -> None:
    assert route_queue("inventory.stock.below_reorder") == DEFAULT_QUEUE
    assert route_queue("acme.loyalty.points_awarded") == DEFAULT_QUEUE


def test_route_queue_never_selects_webhooks_queue() -> None:
    for event_type in (
        "sales.SalesOrder.created",
        "sales.SalesOrder.workflow.Approved",
        "inventory.stock.below_reorder",
        "tenant.subscribed",
    ):
        assert route_queue(event_type) != WEBHOOKS_QUEUE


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


class OutboxSeed:
    """Tracks outbox rows and queue messages one test creates."""

    def __init__(self, admin: asyncpg.Connection) -> None:
        self._admin = admin
        self.tenant_ids: list[UUID] = []
        self.event_ids: list[UUID] = []

    def new_tenant(self) -> UUID:
        tenant_id = uuid.uuid4()
        self.tenant_ids.append(tenant_id)
        return tenant_id

    async def emit(
        self,
        tenant_id: UUID,
        event_type: str,
        payload: dict[str, str] | None = None,
        *,
        entity_key: str | None = None,
        document_id: UUID | None = None,
    ) -> UUID:
        if tenant_id not in self.tenant_ids:
            self.tenant_ids.append(tenant_id)
        event_id = await self._admin.fetchval(
            "INSERT INTO events.outbox (tenant_id, event_type, entity_key, document_id, payload)"
            " VALUES ($1, $2, $3, $4, $5::jsonb) RETURNING id",
            tenant_id,
            event_type,
            entity_key,
            document_id,
            json.dumps(payload if payload is not None else {}),
        )
        assert isinstance(event_id, UUID)
        self.event_ids.append(event_id)
        return event_id

    async def pending_count(self, tenant_id: UUID) -> int:
        count = await self._admin.fetchval(
            "SELECT count(*) FROM events.outbox WHERE tenant_id = $1 AND dispatched_at IS NULL",
            tenant_id,
        )
        assert isinstance(count, int)
        return count

    async def queued_bodies(self, queue: str) -> list[dict[str, Any]]:
        rows = await self._admin.fetch(
            f"SELECT message FROM {QUEUE_TABLES[queue]} WHERE message->>'tenant_id' = ANY($1)",
            [str(t) for t in self.tenant_ids],
        )
        return [json.loads(row["message"]) for row in rows]

    async def cleanup(self) -> None:
        try:
            for queue in MANAGED_QUEUES:
                msg_ids = await self._admin.fetch(
                    f"SELECT msg_id FROM {QUEUE_TABLES[queue]}"
                    " WHERE message->>'tenant_id' = ANY($1)",
                    [str(t) for t in self.tenant_ids],
                )
                if msg_ids:
                    await self._admin.execute(
                        "SELECT pgmq.archive($1, $2::bigint[])",
                        queue,
                        [row["msg_id"] for row in msg_ids],
                    )
        finally:
            # Row deletion must run even if queue cleanup fails, so a
            # failed test never leaks pending rows for the next run.
            if self.tenant_ids:
                await self._admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = ANY($1::uuid[])",
                    self.tenant_ids,
                )


@pytest_asyncio.fixture
async def seed(admin: asyncpg.Connection) -> AsyncIterator[OutboxSeed]:
    state = OutboxSeed(admin)
    try:
        yield state
    finally:
        await state.cleanup()


async def test_dispatch_batch_sends_message_and_marks_dispatched(
    admin: asyncpg.Connection, worker: asyncpg.Connection, seed: OutboxSeed
) -> None:
    tenant_id = seed.new_tenant()
    document_id = uuid.uuid4()
    event_id = await seed.emit(
        tenant_id,
        "crm.Customer.created",
        {"name": "C-1"},
        entity_key="crm.Customer",
        document_id=document_id,
    )

    dispatched = await dispatch_batch(worker, batch_size=10, tenant_ids=[tenant_id])

    assert len(dispatched) == 1
    assert dispatched[0].event_id == event_id
    assert dispatched[0].queue == EVENTS_QUEUE
    assert dispatched[0].tenant_id == tenant_id
    assert await seed.pending_count(tenant_id) == 0
    bodies = await seed.queued_bodies(EVENTS_QUEUE)
    assert len(bodies) == 1
    assert bodies[0] == {
        "event_id": str(event_id),
        "tenant_id": str(tenant_id),
        "event_type": "crm.Customer.created",
        "entity_key": "crm.Customer",
        "document_id": str(document_id),
        "payload": {"name": "C-1"},
    }


async def test_dispatch_batch_routes_custom_events_to_default_queue(
    worker: asyncpg.Connection, seed: OutboxSeed
) -> None:
    tenant_id = seed.new_tenant()
    await seed.emit(tenant_id, "inventory.stock.below_reorder", {"qty": "0"})

    dispatched = await dispatch_batch(worker, batch_size=10, tenant_ids=[tenant_id])

    assert [event.queue for event in dispatched] == [DEFAULT_QUEUE]
    assert await seed.queued_bodies(DEFAULT_QUEUE) != []
    assert await seed.queued_bodies(EVENTS_QUEUE) == []


async def test_crash_between_send_and_commit_redelivers_same_event_id(
    admin: asyncpg.Connection, worker: asyncpg.Connection, seed: OutboxSeed
) -> None:
    """Rollback after pgmq.send keeps the row pending; redelivery reuses the event_id."""
    tenant_id = seed.new_tenant()
    event_id = await seed.emit(tenant_id, "crm.Customer.updated", entity_key="crm.Customer")

    transaction = worker.transaction()
    await transaction.start()
    try:
        rows = await worker.fetch(
            "SELECT id FROM events.outbox WHERE dispatched_at IS NULL AND tenant_id = $1"
            " ORDER BY created_at, id LIMIT 10 FOR UPDATE SKIP LOCKED",
            tenant_id,
        )
        assert [row["id"] for row in rows] == [event_id]
        await worker.execute(
            "SELECT pgmq.send('events', $1::jsonb)",
            json.dumps({"event_id": str(event_id)}),
        )
    finally:
        await transaction.rollback()  # the crash: send and lock both vanish

    assert await seed.pending_count(tenant_id) == 1
    assert await seed.queued_bodies(EVENTS_QUEUE) == []

    dispatched = await dispatch_batch(worker, batch_size=10, tenant_ids=[tenant_id])

    assert [event.event_id for event in dispatched] == [event_id]
    bodies = await seed.queued_bodies(EVENTS_QUEUE)
    assert [body["event_id"] for body in bodies] == [str(event_id)]


async def test_locked_rows_are_skipped_by_second_dispatcher(
    worker: asyncpg.Connection, seed: OutboxSeed
) -> None:
    """A dispatcher holding row locks hides those rows from its peer (SKIP LOCKED)."""
    second = await asyncpg.connect(WORKER_DSN)
    try:
        tenant_id = seed.new_tenant()
        await seed.emit(tenant_id, "crm.Customer.created", entity_key="crm.Customer")

        transaction = worker.transaction()
        await transaction.start()
        try:
            held = await worker.fetch(
                "SELECT id FROM events.outbox WHERE dispatched_at IS NULL AND tenant_id = $1"
                " ORDER BY created_at, id LIMIT 10 FOR UPDATE SKIP LOCKED",
                tenant_id,
            )
            assert len(held) == 1
            assert await dispatch_batch(second, batch_size=10, tenant_ids=[tenant_id]) == []
        finally:
            await transaction.rollback()

        assert await seed.pending_count(tenant_id) == 1
    finally:
        await second.close()


async def test_concurrent_dispatchers_dispatch_each_row_once(
    worker: asyncpg.Connection, seed: OutboxSeed
) -> None:
    second = await asyncpg.connect(WORKER_DSN)
    try:
        tenant_id = seed.new_tenant()
        for index in range(12):
            await seed.emit(tenant_id, f"crm.Customer.{'created' if index % 2 == 0 else 'updated'}")

        first_result, second_result = await asyncio.gather(
            dispatch_batch(worker, batch_size=12, tenant_ids=[tenant_id]),
            dispatch_batch(second, batch_size=12, tenant_ids=[tenant_id]),
        )

        delivered = [event.event_id for event in (*first_result, *second_result)]
        assert len(delivered) == 12
        assert len(set(delivered)) == 12
        assert await seed.pending_count(tenant_id) == 0
        bodies = await seed.queued_bodies(EVENTS_QUEUE)
        assert sorted(str(body["event_id"]) for body in bodies) == sorted(str(e) for e in delivered)
    finally:
        await second.close()


async def test_one_worker_dispatches_rows_from_several_tenants(
    worker: asyncpg.Connection, seed: OutboxSeed
) -> None:
    tenants = [seed.new_tenant() for _ in range(3)]
    for tenant_id in tenants:
        await seed.emit(tenant_id, "crm.Customer.created", entity_key="crm.Customer")
        await seed.emit(tenant_id, "acme.loyalty.points_awarded", {"points": "10"})

    dispatched = await dispatch_batch(worker, batch_size=10, tenant_ids=tenants)

    assert len(dispatched) == 6
    assert sorted(event.tenant_id for event in dispatched) == sorted(tenants * 2)
    assert sum(1 for event in dispatched if event.queue == EVENTS_QUEUE) == 3
    assert sum(1 for event in dispatched if event.queue == DEFAULT_QUEUE) == 3
    for tenant_id in tenants:
        assert await seed.pending_count(tenant_id) == 0


async def test_dispatch_batch_with_empty_outbox_returns_empty(
    worker: asyncpg.Connection, seed: OutboxSeed
) -> None:
    tenant_id = seed.new_tenant()
    assert await dispatch_batch(worker, batch_size=10, tenant_ids=[tenant_id]) == []


async def test_run_forever_dispatches_until_stopped(
    admin: asyncpg.Connection, seed: OutboxSeed
) -> None:
    tenant_id = seed.new_tenant()
    await seed.emit(tenant_id, "crm.Customer.created", entity_key="crm.Customer")
    settings = DispatcherSettings(batch_size=10, poll_interval_seconds=0.05)
    stop = asyncio.Event()

    task = asyncio.create_task(run_forever(settings, stop_event=stop, tenant_ids=[tenant_id]))
    try:
        for _ in range(400):
            if await seed.pending_count(tenant_id) == 0:
                break
            await asyncio.sleep(0.01)
        assert await seed.pending_count(tenant_id) == 0
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=10)
    assert task.done() and not task.cancelled()
