"""Transactional outbox dispatcher: ``events.outbox`` -> queue (§13.1, §13.3).

Each loop iteration moves pending rows into the queue transport in **one**
transaction: rows are locked with ``SELECT ... FOR UPDATE SKIP LOCKED``,
one message is sent per row, ``dispatched_at`` is set, and the transaction
commits. At-least-once semantics: a crash between ``queue.send`` and the
commit rolls both back, so the redelivered message carries the same
``event_id`` (the outbox row id) and nothing is ever lost.
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final
from uuid import UUID

import asyncpg
from erp_core.data import NOW, In, Table, update_where
from erp_core.db import EngineConnection
from erp_core.outbox import is_standard_event_type
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_worker.realtime_hints import publish_hints_for_batch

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
#: Reserved for outbound webhook deliveries (a later phase fills it).
WEBHOOKS_QUEUE: Final[str] = "webhooks"

#: Every queue the dispatcher may send to.
DISPATCH_QUEUES: Final[tuple[str, ...]] = (EVENTS_QUEUE, DEFAULT_QUEUE)

#: NOTIFY channel fired per outbox insert (migration 0008).
OUTBOX_CHANNEL: Final[str] = "outbox_events"

#: The outbox as the worker writes it (SLA events in, dispatch stamps out).
OUTBOX: Final = Table(
    "events.outbox",
    columns=("event_type", "entity_key", "document_id", "payload", "dispatched_at"),
)


class DispatcherSettings(BaseSettings):
    """Worker settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix="WORKER_")

    database_url: SecretStr = Field(
        default=SecretStr("postgresql://erp_worker:postgres@127.0.0.1:55433/justerp"),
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
    ``None`` dispatches every tenant.
    """
    if batch_size < 1:
        raise ValueError(f"batch_size must be positive, got {batch_size}")
    dispatched: list[DispatchedEvent] = []
    async with connection.transaction():
        if tenant_ids is None:
            rows = await connection.fetch(
                "SELECT id, tenant_id, event_type, entity_key, document_id, payload"
                " FROM events.outbox"
                " WHERE dispatched_at IS NULL"
                " ORDER BY created_at, id LIMIT $1 FOR UPDATE SKIP LOCKED",
                batch_size,
            )
        else:
            rows = await connection.fetch(
                "SELECT id, tenant_id, event_type, entity_key, document_id, payload"
                " FROM events.outbox"
                " WHERE dispatched_at IS NULL AND tenant_id = ANY($2::uuid[])"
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
                "payload": json.loads(row["payload"]),
            }
            queue_msg_id = await connection.fetchval(
                "SELECT queue.send($1, $2::jsonb)", queue, json.dumps(body)
            )
            if queue_msg_id is None:
                raise RuntimeError(f"queue.send returned no message id for event {row['id']}")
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
    stop_event: asyncio.Event | None = None,
    tenant_ids: Collection[UUID] | None = None,
) -> None:
    """Poll the outbox until ``stop_event`` is set (SIGTERM/SIGINT by default).

    A ``LISTEN`` on the outbox channel wakes the loop early when new rows
    arrive; the poll interval is the fallback, so a missed notify only
    delays delivery. Each iteration runs on its own pooled connection.
    ``tenant_ids`` scopes every batch (targeted redelivery); ``None``
    dispatches every tenant.
    """
    resolved = settings or DispatcherSettings()
    stop = stop_event if stop_event is not None else _shutdown_event()
    pool = await asyncpg.create_pool(
        resolved.database_url.get_secret_value(),
        min_size=1,
        max_size=resolved.pool_max_size,
        # Same pooler note as the engine (ARCHITECTURE.md §6.6).
        statement_cache_size=0,
    )
    listener = await asyncpg.connect(resolved.database_url.get_secret_value())
    wake = asyncio.Event()
    try:
        await listener.add_listener(OUTBOX_CHANNEL, lambda *args: wake.set())
        logger.info(
            "outbox dispatcher started",
            extra={
                "batch_size": resolved.batch_size,
                "poll_interval": resolved.poll_interval_seconds,
            },
        )
        while not stop.is_set():
            async with pool.acquire() as connection:
                dispatched = await dispatch_batch(
                    connection, batch_size=resolved.batch_size, tenant_ids=tenant_ids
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
            if len(dispatched) >= resolved.batch_size:
                continue  # backlog: drain before sleeping
            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), timeout=resolved.poll_interval_seconds)
            except TimeoutError:
                pass  # poll interval elapsed: loop around and check again
            except asyncio.CancelledError:
                break
    finally:
        await listener.close()
        await pool.close()
        logger.info("outbox dispatcher stopped")


def _shutdown_event() -> asyncio.Event:
    """An event set by SIGTERM/SIGINT for graceful shutdown."""
    stop = asyncio.Event()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return stop
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, ValueError):
            continue
    return stop
