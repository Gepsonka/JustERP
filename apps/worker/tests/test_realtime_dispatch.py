"""Dispatcher realtime-hint integration (``ARCHITECTURE.md`` §17.3).

Runs :func:`dispatch_batch` on real outbox rows: one notify per document
(received with ``LISTEN``), and a row whose notify fails (payload over the
8000-byte ``pg_notify`` limit) is still marked dispatched instead of
retrying forever. Kept out of ``test_dispatcher.py`` (owned by ticket
#325); the pure hint-selection rules live in ``test_realtime_hints.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_worker.dispatcher import dispatch_batch
from erp_worker.realtime_hints import REALTIME_CHANNEL

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
WORKER_DSN = os.environ.get(
    "WORKER_DATABASE_URL",
    "postgresql://erp_worker:postgres@127.0.0.1:54322/postgres",
)

pytestmark = pytest.mark.db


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
async def listener(
    admin: asyncpg.Connection,
) -> AsyncIterator[tuple[asyncpg.Connection, list[dict[str, object]]]]:
    """A ``LISTEN`` connection collecting every realtime hint payload."""
    received: list[dict[str, object]] = []
    listen_conn = await asyncpg.connect(ADMIN_DSN)
    ending = asyncio.Event()

    def _on_notify(_conn: object, _pid: int, _channel: str, payload: str) -> None:
        received.append(json.loads(payload))

    await listen_conn.add_listener(REALTIME_CHANNEL, _on_notify)
    try:
        yield listen_conn, received
    finally:
        ending.set()
        await listen_conn.close()


async def _emit(  # noqa: PLR0917 test helper; every argument is a distinct required fixture value
    admin: asyncpg.Connection,
    tenant_id: UUID,
    event_type: str,
    entity_key: str | None,
    document_id: UUID | None,
    payload: dict[str, object],
) -> UUID:
    row_id = await admin.fetchval(
        "INSERT INTO events.outbox (tenant_id, event_type, entity_key, document_id, payload)"
        " VALUES ($1, $2, $3, $4, $5::jsonb) RETURNING id",
        tenant_id,
        event_type,
        entity_key,
        document_id,
        json.dumps(payload),
    )
    assert isinstance(row_id, UUID)
    return row_id


async def _cleanup(admin: asyncpg.Connection, tenant_id: UUID) -> None:
    await admin.execute(
        "DELETE FROM queue.q_events WHERE message->>'tenant_id' = $1", str(tenant_id)
    )
    await admin.execute(
        "DELETE FROM queue.q_default WHERE message->>'tenant_id' = $1", str(tenant_id)
    )
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)


async def _wait_for(received: list[dict[str, object]], count: int, timeout: float = 10.0) -> None:  # noqa: ASYNC109 test deadline for the polling loop
    async def _wait() -> None:
        while len(received) < count:  # noqa: ASYNC110 polls a plain list that the listener callback appends to
            await asyncio.sleep(0.02)

    await asyncio.wait_for(_wait(), timeout=timeout)


async def test_dispatch_batch_notifies_once_per_document(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    listener: tuple[asyncpg.Connection, list[dict[str, object]]],
) -> None:
    _, received = listener
    tenant_id = uuid.uuid4()
    try:
        doc_a = uuid.uuid4()
        doc_b = uuid.uuid4()
        doc_w = uuid.uuid4()
        await _emit(admin, tenant_id, "t99.Widget.created", "t99.Widget", doc_a, {"version": 1})
        await _emit(admin, tenant_id, "t99.Widget.updated", "t99.Widget", doc_b, {"version": 2})
        # One workflow transition emits three rows for one document but
        # must notify exactly once, naming the lifecycle kind.
        await _emit(
            admin,
            tenant_id,
            "t99.Widget.workflow.transition",
            "t99.Widget",
            doc_w,
            {"version": 2},
        )
        await _emit(
            admin,
            tenant_id,
            "t99.Widget.workflow.Approved",
            "t99.Widget",
            doc_w,
            {"version": 2},
        )
        await _emit(admin, tenant_id, "t99.Widget.submitted", "t99.Widget", doc_w, {"version": 2})

        dispatched = await dispatch_batch(worker, batch_size=10, tenant_ids=[tenant_id])

        assert len(dispatched) == 5
        # Wait for the batch, then settle: every notify is already in
        # flight at commit, so anything beyond these three afterwards is
        # a duplicate the dedup failed to collapse (a dict keyed by id
        # would hide them).
        await _wait_for(received, 3)
        await asyncio.sleep(0.5)
        ours = [item for item in received if item.get("tenant_id") == str(tenant_id)]
        assert ours == [
            {
                "tenant_id": str(tenant_id),
                "entity": "t99.Widget",
                "id": str(doc_a),
                "version": 1,
                "event": "created",
            },
            {
                "tenant_id": str(tenant_id),
                "entity": "t99.Widget",
                "id": str(doc_b),
                "version": 2,
                "event": "updated",
            },
            {
                "tenant_id": str(tenant_id),
                "entity": "t99.Widget",
                "id": str(doc_w),
                "version": 2,
                "event": "submitted",
            },
        ]
    finally:
        await _cleanup(admin, tenant_id)


async def test_dispatch_batch_marks_row_dispatched_when_notify_fails(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    listener: tuple[asyncpg.Connection, list[dict[str, object]]],
) -> None:
    _, received = listener
    tenant_id = uuid.uuid4()
    try:
        giant_entity = "t99." + "W" * 9000
        giant_id = await _emit(
            admin,
            tenant_id,
            f"{giant_entity}.created",
            giant_entity,
            uuid.uuid4(),
            {"version": 1},
        )
        doc_ok = uuid.uuid4()
        ok_id = await _emit(
            admin, tenant_id, "t99.Widget.created", "t99.Widget", doc_ok, {"version": 1}
        )

        dispatched = await dispatch_batch(worker, batch_size=10, tenant_ids=[tenant_id])

        # Both rows moved (no infinite retry): the over-long notify fails
        # inside its savepoint while the outbox move still commits.
        assert {event.event_id for event in dispatched} == {giant_id, ok_id}
        marked = await admin.fetchval(
            "SELECT dispatched_at FROM events.outbox WHERE id = $1", giant_id
        )
        assert marked is not None
        await _wait_for(received, 1)
        assert all(len(json.dumps(item)) <= 8000 for item in received)
        assert {str(item["id"]) for item in received} == {str(doc_ok)}
    finally:
        await _cleanup(admin, tenant_id)
