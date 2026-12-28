"""Transactional outbox dispatcher: ``events.outbox`` -> queue (§13.1, §13.3).

Each loop iteration moves pending rows into the queue transport in **one**
transaction: rows are locked with ``SELECT ... FOR UPDATE SKIP LOCKED``,
one message is sent per row, ``dispatched_at`` is set, and the transaction
commits. At-least-once semantics: a crash between the queue send and the
commit rolls both back, so the redelivered message carries the same
``event_id`` (the outbox row id) and nothing is ever lost.

The message names the event and says nothing of its payload, which the runner
reads from the outbox when a handler starts. So no value of a record gets into
the queue, its archive or a dead letter, and an anonymization finds the payload
in one place (issue #568).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Collection
from dataclasses import dataclass
from typing import Final
from uuid import UUID

import asyncpg
from erp_core import queue as job_queue
from erp_core.data import NOW, In, update_where
from erp_core.db import DEFAULT_DATABASE_URL, CheckedConnection, EngineConnection, cut_after
from erp_core.outbox import OUTBOX_CHANNEL as PUBLISHED_OUTBOX_CHANNEL
from erp_core.outbox import is_standard_event_type
from erp_core.tables import OUTBOX
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_worker.database import CONNECT_SECONDS, Database, DatabaseAwayError, open_pool
from erp_worker.realtime_hints import publish_hints_for_batch
from erp_worker.shutdown import first_of

__all__ = [
    "DEFAULT_QUEUE",
    "DISPATCH_QUEUES",
    "EVENTS_QUEUE",
    "LONG_QUEUE",
    "WEBHOOKS_QUEUE",
    "DispatchedEvent",
    "DispatcherSettings",
    "dispatch_batch",
    "route_queue",
    "run_forever",
]

logger = logging.getLogger(__name__)

#: Queue for standard document events (§13.2).
EVENTS_QUEUE: Final[str] = "events"
#: Queue for custom events and general jobs.
DEFAULT_QUEUE: Final[str] = "default"
#: Queue for slow work (imports, PDFs, month-end). Filled by job producers.
LONG_QUEUE: Final[str] = "long"
#: Queue for outbound webhook deliveries. The webhooks module fills it.
WEBHOOKS_QUEUE: Final[str] = "webhooks"

#: Every queue the dispatcher may send to.
DISPATCH_QUEUES: Final[tuple[str, ...]] = (EVENTS_QUEUE, DEFAULT_QUEUE)

#: So long one batch may take.
BATCH_SECONDS: Final = 120.0

#: The wake-up channel: the engine publishes on it after a transaction that
#: wrote outbox rows commits (:func:`erp_core.outbox.publish_outbox`).
OUTBOX_CHANNEL: Final[str] = PUBLISHED_OUTBOX_CHANNEL


class DispatcherSettings(BaseSettings):
    """Worker settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix="WORKER_")

    database_url: SecretStr = Field(
        default=SecretStr(DEFAULT_DATABASE_URL), validation_alias="DATABASE_URL"
    )
    batch_size: int = Field(default=100, ge=1, le=10_000)
    poll_interval_seconds: float = Field(default=1.0, ge=0.05, le=300.0)
    pool_max_size: int = Field(default=5, ge=1, le=50)


@dataclass(frozen=True, slots=True)
class DispatchedEvent:
    """One outbox row moved to the queue transport."""

    queue: str
    queue_msg_id: int
    event_id: UUID
    tenant_id: UUID
    event_type: str


def route_queue(event_type: str) -> str:
    """Pick the queue for ``event_type`` (§13.3).

    Standard document events go to the ``events`` queue; custom events
    (``ctx.emit``) go to ``default``. ``webhooks`` stays reserved for the
    later outbound-webhook phase, so nothing routes there yet.
    """
    if is_standard_event_type(event_type):
        return EVENTS_QUEUE
    return DEFAULT_QUEUE


async def dispatch_batch(
    connection: EngineConnection,
    *,
    batch_size: int = 100,
    tenant_ids: Collection[UUID] | None = None,
) -> list[DispatchedEvent]:
    """Move up to ``batch_size`` pending rows to the queue transport in one transaction.

    ``connection`` must not already be inside a transaction. Concurrent
    dispatchers never take the same row: claimed rows stay locked until
    this transaction commits (``SKIP LOCKED`` skips them elsewhere).
    ``tenant_ids`` scopes the batch to those tenants (targeted redelivery);
    ``None`` dispatches every tenant. The rows of a suspended tenant wait here
    until it is reopened.
    """
    if batch_size < 1:
        raise ValueError(f"batch_size must be positive, got {batch_size}")
    dispatched: list[DispatchedEvent] = []
    async with connection.transaction():
        if tenant_ids is None:
            rows = await connection.fetch(
                "SELECT id, tenant_id, event_type, entity_key, document_id, payload"
                " FROM events.outbox"
                " WHERE dispatched_at IS NULL AND tenant_id NOT IN"
                " (SELECT id FROM core.tenant WHERE status = 'suspended')"
                " ORDER BY created_at, id LIMIT $1 FOR UPDATE SKIP LOCKED",
                batch_size,
            )
        else:
            rows = await connection.fetch(
                "SELECT id, tenant_id, event_type, entity_key, document_id, payload"
                " FROM events.outbox"
                " WHERE dispatched_at IS NULL AND tenant_id = ANY($2::uuid[])"
                " AND tenant_id NOT IN (SELECT id FROM core.tenant WHERE status = 'suspended')"
                " ORDER BY created_at, id LIMIT $1 FOR UPDATE SKIP LOCKED",
                batch_size,
                list(tenant_ids),
            )
        if not rows:
            return []
        for row in rows:
            queue = route_queue(row["event_type"])
            body = {
                "event_id": str(row["id"]),
                "tenant_id": str(row["tenant_id"]),
                "event_type": row["event_type"],
                "entity_key": row["entity_key"],
                "document_id": str(row["document_id"]) if row["document_id"] is not None else None,
            }
            queue_msg_id = await job_queue.send(connection, queue, body)
            dispatched.append(
                DispatchedEvent(
                    queue=queue,
                    queue_msg_id=int(queue_msg_id),
                    event_id=row["id"],
                    tenant_id=row["tenant_id"],
                    event_type=row["event_type"],
                )
            )
        # Live invalidation hints in the same transaction (§17.3): one
        # notify per document, each in its own savepoint, so a failed
        # notify never blocks the outbox move (it logs inside).
        await publish_hints_for_batch(connection, rows)
        # One set-based update per tenant in the batch: the write layer
        # confines every write to one tenant.
        by_tenant: dict[UUID, list[UUID]] = {}
        for row in rows:
            by_tenant.setdefault(row["tenant_id"], []).append(row["id"])
        for tenant_id, event_ids in by_tenant.items():
            await update_where(
                connection,
                OUTBOX,
                {"dispatched_at": NOW},
                {"id": In(event_ids)},
                tenant_id=tenant_id,
            )
    return dispatched


async def run_forever(
    settings: DispatcherSettings | None = None,
    *,
    stop_event: asyncio.Event,
    tenant_ids: Collection[UUID] | None = None,
    database: Database | None = None,
) -> None:
    """Poll the outbox until ``stop_event`` is set.

    A ``LISTEN`` on the outbox channel wakes the loop early when new rows
    arrive; the poll interval is the fallback, so a missed notify only
    delays delivery. Each iteration runs on its own pooled connection.
    ``tenant_ids`` scopes every batch (targeted redelivery); ``None``
    dispatches every tenant. While the ``database`` is away the loop waits.
    """
    resolved = settings or DispatcherSettings()
    link = (database or Database()).link("outbox dispatcher", stop_event)
    dsn = resolved.database_url.get_secret_value()
    async with open_pool(dsn, max_size=resolved.pool_max_size) as pool:
        logger.info(
            "outbox dispatcher started",
            extra={
                "batch_size": resolved.batch_size,
                "poll_interval": resolved.poll_interval_seconds,
            },
        )
        while not stop_event.is_set():
            async with link.trying(), _woken_by_new_rows(dsn) as (listener, wake):
                while not stop_event.is_set():
                    if listener.is_closed():
                        raise DatabaseAwayError("the listening connection was closed")
                    dispatched = await _dispatch_one_batch(pool, resolved, tenant_ids)
                    link.reached()
                    if dispatched >= resolved.batch_size:
                        continue  # backlog: drain before sleeping
                    wake.clear()
                    # A notify, the stop signal or the poll interval, whichever is first.
                    await first_of(
                        wake.wait(), stop_event.wait(), seconds=resolved.poll_interval_seconds
                    )
    logger.info("outbox dispatcher stopped")


@contextlib.asynccontextmanager
async def _woken_by_new_rows(
    dsn: str,
) -> AsyncIterator[tuple[asyncpg.Connection, asyncio.Event]]:
    """A connection that listens for new outbox rows, and the event it sets."""
    wake = asyncio.Event()
    listener = await asyncpg.connect(
        dsn, timeout=CONNECT_SECONDS, connection_class=CheckedConnection
    )
    try:
        with cut_after(listener, CONNECT_SECONDS):
            await listener.add_listener(OUTBOX_CHANNEL, lambda *args: wake.set())
        listener.add_termination_listener(lambda *args: wake.set())
        yield listener, wake
    finally:
        with contextlib.suppress(OSError, asyncpg.InterfaceError, asyncpg.PostgresError):
            await listener.close(timeout=CONNECT_SECONDS)


async def _dispatch_one_batch(
    pool: asyncpg.Pool, settings: DispatcherSettings, tenant_ids: Collection[UUID] | None
) -> int:
    async with pool.acquire(timeout=CONNECT_SECONDS) as connection:
        with cut_after(connection, BATCH_SECONDS):
            dispatched = await dispatch_batch(
                connection, batch_size=settings.batch_size, tenant_ids=tenant_ids
            )
    if dispatched:
        by_queue: dict[str, int] = {}
        for event in dispatched:
            by_queue[event.queue] = by_queue.get(event.queue, 0) + 1
        logger.info(
            "dispatched %d outbox event(s): %s",
            len(dispatched),
            ", ".join(f"{queue}={count}" for queue, count in sorted(by_queue.items())),
            extra={"dispatched": len(dispatched), "by_queue": by_queue},
        )
    return len(dispatched)
