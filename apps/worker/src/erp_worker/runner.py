"""Job and event-handler runtime (issue #30, ``ARCHITECTURE.md`` §10.5, §13.3).

The dispatcher moves outbox rows to the queue transport; this module runs the other half:
per-queue consumer pools read messages and execute handlers inside engine
transactions (a connection scoped to the message's tenant).

Message bodies come in two shapes. Outbox events keep the dispatcher's
flat shape (``event_type`` present); direct job enqueues carry ``handler``::

    event: {"event_id", "tenant_id", "event_type", "entity_key",
            "document_id", "payload", "attempts"?: {handler: int}}
    job:   {"handler", "tenant_id", "payload": {"args", "kwargs"},
            "event_id"?, "attempts"?: int}

Idempotency is keyed by ``event_id``: the ``(tenant, handler, event)``
delivery row is inserted in the same transaction as the handler's side
effects, so a redelivered message finds the row and skips its side
effects. Jobs carry an ``event_id`` when the enqueue is naturally
idempotent (the scheduler sets a deterministic one per tick); without
one the handler runs unguarded and must be idempotent on business keys.

Retries use exponential backoff with full jitter
(:func:`erp_core.jobs.retry_delay_seconds`): the failed message is
archived and re-sent with ``delay_seconds``. Exhausted messages land in
``events.dead_letters`` with the last error.

A ``CancelledError`` means two things. The worker cancels a consumer when it
shuts down (``Task.cancelling()`` is then set): the attempt is undone and the
message stays queued. A job whose commit had already begun and went through is
archived first, so it does not run again. Raised with nobody asking, it is an ordinary failed
attempt, so it cannot end a queue's consumer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

if TYPE_CHECKING:
    from erp_core.modules.features import FeaturesView
    from erp_core.services import ServiceRegistry

import asyncpg
from erp_core import queue as job_queue
from erp_core.data import NOW, Table, insert, update, upsert
from erp_core.db import (
    DEFAULT_DATABASE_URL,
    CheckedConnection,
    EngineTransaction,
    engine_transaction_for_job,
)
from erp_core.events import EventHandlerRegistry, WorkerEvent
from erp_core.jobs import (
    JobRegistry,
    RetryPolicy,
    ScheduleRegistry,
    UnknownJobError,
    retry_delay_seconds,
)
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

#: Queue visibility timeout for a consumed batch: the handler must finish
#: (or the message be requeued) inside this window, or the queue redelivers.
VISIBILITY_TIMEOUT_SECONDS: Final[int] = 60

#: Advisory lock key for scheduler leadership (``pg_try_advisory_lock``).
SCHEDULER_LOCK_KEY: Final[int] = 939472

HANDLER_DELIVERIES: Final = Table(
    "events.handler_deliveries",
    columns=("attempts", "finished_at"),
    key=("handler", "event_id"),
)
DEAD_LETTERS: Final = Table(
    "events.dead_letters",
    columns=("queue", "handler", "event_id", "message", "attempts", "last_error"),
)


class RunnerSettings(BaseSettings):
    """Worker runtime settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix="WORKER_")

    database_url: SecretStr = Field(
        default=SecretStr(DEFAULT_DATABASE_URL), validation_alias="DATABASE_URL"
    )
    queues: tuple[str, ...] = Field(default=("events", "default", "long"))
    concurrency_per_queue: int = Field(default=4, ge=1, le=32)
    message_batch_size: int = Field(default=10, ge=1, le=100)
    visibility_timeout_seconds: int = Field(default=VISIBILITY_TIMEOUT_SECONDS, ge=5, le=3600)
    poll_interval_seconds: float = Field(default=1.0, ge=0.05, le=300.0)
    pool_max_size: int = Field(default=5, ge=1, le=50)


@dataclass(frozen=True, slots=True)
class HandlerContext:
    """What handlers receive next to the event: tenant + engine connection.

    ``connection`` is inside the handler's engine transaction: every query
    on it is scoped to ``tenant_id`` by the engine and commits atomically
    with the delivery record.
    """

    tenant_id: UUID
    event_id: UUID | None
    connection: asyncpg.Connection

    @property
    def features(self) -> FeaturesView:
        """Tenant-scoped feature facade for this handler (``ARCHITECTURE.md`` §9.12).

        ``await ctx.features.available("id")`` gates optional behavior;
        ``await ctx.features.call(...)`` degrades (typed skip) instead of
        raising when the provider is absent. Enablement loads on the
        handler's connection and is cached per process and tenant.
        """
        from erp_core.modules.features import features_for

        connection = self.connection
        tenant_id = self.tenant_id

        async def _load_enabled() -> set[str]:
            rows = await connection.fetch(
                "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
                tenant_id,
            )
            return {str(row["module"]) for row in rows}

        return features_for(str(tenant_id), enabled_loader=_load_enabled)

    @property
    def services(self) -> ServiceRegistry:
        """Process-wide services; ``services.optional(name)`` never raises."""
        from erp_core.services import get_service_registry

        return get_service_registry()


@dataclass(frozen=True, slots=True)
class DetachedContext:
    """What a ``transaction=False`` job receives: the tenant, no connection.

    The job waits for other servers without holding a database connection and
    opens a short engine transaction whenever it reads or writes.
    """

    tenant_id: UUID
    event_id: UUID | None
    engine_pool: asyncpg.Pool

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[HandlerContext]:
        """One tenant-scoped engine transaction, committed when the block ends."""
        async with engine_transaction_for_job(
            tenant_id=self.tenant_id, pool=self.engine_pool
        ) as tx:
            yield HandlerContext(
                tenant_id=self.tenant_id, event_id=self.event_id, connection=tx.connection
            )


@dataclass(frozen=True, slots=True)
class HandlerOutcome:
    """How one handler attempt resolved (drives archive vs requeue)."""

    disposition: Literal["ok", "skipped_done", "skipped_inflight", "retry", "dead"]
    delay_seconds: float = 0.0
    last_error: str = ""


async def enqueue_job(
    connection: asyncpg.Connection,
    *,
    queue: str,
    handler: str,
    tenant_id: UUID,
    payload: Mapping[str, Any] | None = None,
    event_id: UUID | None = None,
    delay_seconds: int = 0,
) -> int:
    """Enqueue a ``@job`` call on ``queue`` with the tenant context serialized.

    Usable from engine code (requests, hooks, other jobs) on any
    connection: the runner restores the tenant from the message body.
    ``event_id`` makes the enqueue idempotent when the caller has a
    natural key for it (the scheduler always sets one).
    """
    body: dict[str, Any] = {
        "handler": handler,
        "tenant_id": str(tenant_id),
        "payload": dict(payload) if payload else {},
        "attempts": 0,
    }
    if event_id is not None:
        body["event_id"] = str(event_id)
    return await job_queue.send(connection, queue, body, delay_seconds=delay_seconds)


async def _claim_delivery(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    handler: str,
    event_id: UUID,
    attempts: int,
) -> Literal["run", "done", "inflight"]:
    """Claim ``(tenant, handler, event)`` for this attempt.

    Inserts the delivery row; a conflicting row means this event already
    ran to completion (``done``) or is running concurrently (``inflight``)
    — either way the caller must not run side effects again.
    """
    row = await upsert(
        connection,
        HANDLER_DELIVERIES,
        {"handler": handler, "event_id": event_id, "attempts": attempts},
        conflict=["handler", "event_id"],
        tenant_id=tenant_id,
    )
    if row is not None:
        return "run"
    existing = await connection.fetchval(
        "SELECT finished_at FROM events.handler_deliveries"
        " WHERE tenant_id = $1 AND handler = $2 AND event_id = $3",
        tenant_id,
        handler,
        event_id,
    )
    if existing is not None:
        return "done"
    return "inflight"


async def _file_dead_letter(
    connection: asyncpg.Connection,
    *,
    queue: str,
    handler: str,
    tenant_id: UUID,
    event_id: UUID | None,
    message: Mapping[str, Any],
    attempts: int,
    last_error: str,
) -> None:
    """Record an exhausted message for ops triage (``events.dead_letters``)."""
    await insert(
        connection,
        DEAD_LETTERS,
        {
            "queue": queue,
            "handler": handler,
            "event_id": event_id,
            "message": json.dumps(dict(message)),
            "attempts": attempts,
            "last_error": last_error[:5000],
        },
        tenant_id=tenant_id,
    )


def _cancel_requested() -> bool:
    """Whether somebody asked the running task to cancel."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _raise_if_cancelled() -> None:
    """Keep a cancelled attempt cancelled, whatever the handler made of it.

    Shutdown cancels work that outlives its grace period (issue #396). A
    handler that swallows the cancellation, or raises something else on the
    way out, must neither commit nor count as a failed attempt: the
    transaction rolls back and the message stays queued.
    """
    if _cancel_requested():
        raise asyncio.CancelledError


async def _run_handler(call: Coroutine[Any, Any, object], timeout_seconds: float) -> None:
    """Run one handler call in a task of its own, bounded by its timeout.

    Cancelling the consumer still cancels the handler. The other way round it
    does not: a handler that cancels "the current task", or leaves a cancel
    request behind, affects its own attempt and never the consumer's.
    """
    await asyncio.create_task(asyncio.wait_for(call, timeout=timeout_seconds))
    _raise_if_cancelled()


def _retry_or_dead(
    policy: RetryPolicy, failed_attempt: int, last_error: str = ""
) -> HandlerOutcome:
    """Map the attempt count to another try (with backoff) or the dead letter."""
    _raise_if_cancelled()
    if failed_attempt < policy.max_attempts:
        return HandlerOutcome(
            disposition="retry",
            delay_seconds=retry_delay_seconds(policy, failed_attempt),
            last_error=last_error,
        )
    return HandlerOutcome(disposition="dead", last_error=last_error)


async def run_event_handler(
    engine_pool: asyncpg.Pool,
    *,
    handler_name: str,
    fn: Callable[..., Any],
    event: WorkerEvent,
    policy: RetryPolicy,
    timeout_seconds: float,
) -> HandlerOutcome:
    """Run one ``@on_event`` handler in the event's tenant context.

    The delivery row and the side effects commit atomically; a redelivery
    then finds the row and skips. Concurrent execution finds an unfinished
    row and skips (the in-flight attempt owns the outcome).
    """

    async def _invoke(connection: asyncpg.Connection) -> None:
        ctx = HandlerContext(
            tenant_id=event.tenant_id, event_id=event.event_id, connection=connection
        )
        await _run_handler(fn(event, ctx), timeout_seconds)

    try:
        async with engine_transaction_for_job(tenant_id=event.tenant_id, pool=engine_pool) as tx:
            claim = await _claim_delivery(
                tx.connection,
                tenant_id=event.tenant_id,
                handler=handler_name,
                event_id=event.event_id,
                attempts=event.attempts + 1,
            )
            if claim == "done":
                return HandlerOutcome(disposition="skipped_done")
            if claim == "inflight":
                return HandlerOutcome(disposition="skipped_inflight")
            await _invoke(tx.connection)
            await update(
                tx.connection,
                HANDLER_DELIVERIES,
                (handler_name, event.event_id),
                {"finished_at": NOW},
            )
    except TimeoutError:
        logger.warning("handler %s timed out for event %s", handler_name, event.event_id)
        return _retry_or_dead(policy, event.attempts + 1, f"timed out after {timeout_seconds}s")
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, asyncio.CancelledError) and _cancel_requested():
            raise
        logger.warning(
            "handler %s failed for event %s: %s: %s",
            handler_name,
            event.event_id,
            type(exc).__name__,
            exc,
        )
        return _retry_or_dead(policy, event.attempts + 1, f"{type(exc).__name__}: {exc}")
    return HandlerOutcome(disposition="ok")


async def _run_detached(
    ctx: DetachedContext,
    call: Coroutine[Any, Any, object],
    *,
    handler_name: str,
    attempts: int,
    timeout_seconds: float,
) -> HandlerOutcome:
    """Run a ``transaction=False`` job; its delivery is recorded when it is done."""
    if ctx.event_id is not None:
        async with ctx.transaction() as tx:
            finished = await tx.connection.fetchval(
                "SELECT finished_at FROM events.handler_deliveries"
                " WHERE tenant_id = $1 AND handler = $2 AND event_id = $3",
                ctx.tenant_id,
                handler_name,
                ctx.event_id,
            )
        if finished is not None:
            call.close()
            return HandlerOutcome(disposition="skipped_done")
    await _run_handler(call, timeout_seconds)
    if ctx.event_id is not None:
        async with ctx.transaction() as tx:
            await upsert(
                tx.connection,
                HANDLER_DELIVERIES,
                {
                    "handler": handler_name,
                    "event_id": ctx.event_id,
                    "attempts": attempts,
                    "finished_at": NOW,
                },
                conflict=["handler", "event_id"],
                tenant_id=ctx.tenant_id,
            )
    return HandlerOutcome(disposition="ok")


async def run_job_handler(
    engine_pool: asyncpg.Pool,
    *,
    handler_name: str,
    fn: Callable[..., Any],
    tenant_id: UUID,
    event_id: UUID | None,
    payload: Mapping[str, Any],
    attempts_made: int,
    policy: RetryPolicy,
    timeout_seconds: float,
    transaction: bool = True,
) -> HandlerOutcome:
    """Run one ``@job`` function in the message's tenant context.

    With an ``event_id`` the run is claimed exactly like an event handler;
    without one there is no dedupe row, so the function must be idempotent
    on business keys. ``transaction=False`` runs it on a
    :class:`DetachedContext`: a finished delivery is still skipped, but
    nothing marks a running one, so such a job is idempotent as well.
    """
    args = payload.get("args", [])
    kwargs = payload.get("kwargs", {})

    async def _invoke(connection: asyncpg.Connection) -> None:
        ctx = HandlerContext(tenant_id=tenant_id, event_id=event_id, connection=connection)
        await _run_handler(fn(ctx, *args, **kwargs), timeout_seconds)

    tx: EngineTransaction | None = None
    try:
        if not transaction:
            detached = DetachedContext(
                tenant_id=tenant_id, event_id=event_id, engine_pool=engine_pool
            )
            return await _run_detached(
                detached,
                fn(detached, *args, **kwargs),
                handler_name=handler_name,
                attempts=attempts_made + 1,
                timeout_seconds=timeout_seconds,
            )
        async with engine_transaction_for_job(tenant_id=tenant_id, pool=engine_pool) as tx:
            if event_id is not None:
                claim = await _claim_delivery(
                    tx.connection,
                    tenant_id=tenant_id,
                    handler=handler_name,
                    event_id=event_id,
                    attempts=attempts_made + 1,
                )
                if claim == "done":
                    return HandlerOutcome(disposition="skipped_done")
                if claim == "inflight":
                    return HandlerOutcome(disposition="skipped_inflight")
            await _invoke(tx.connection)
            if event_id is not None:
                await update(
                    tx.connection,
                    HANDLER_DELIVERIES,
                    (handler_name, event_id),
                    {"finished_at": NOW},
                )
    except TimeoutError:
        logger.warning("job %s timed out for tenant %s", handler_name, tenant_id)
        return _retry_or_dead(policy, attempts_made + 1, f"timed out after {timeout_seconds}s")
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, asyncio.CancelledError) and _cancel_requested():
            if tx is not None and tx.committed:
                # Shutdown came during the commit, which went through: the
                # caller archives the message, or the job would run again.
                return HandlerOutcome(disposition="ok")
            raise
        logger.warning(
            "job %s failed for tenant %s: %s: %s", handler_name, tenant_id, type(exc).__name__, exc
        )
        return _retry_or_dead(policy, attempts_made + 1, f"{type(exc).__name__}: {exc}")
    return HandlerOutcome(disposition="ok")


def _parse_event(body: Mapping[str, Any]) -> WorkerEvent:
    """Normalize a dispatcher outbox body to a :class:`WorkerEvent`."""
    document_id = body.get("document_id")
    return WorkerEvent(
        event_id=UUID(str(body["event_id"])),
        tenant_id=UUID(str(body["tenant_id"])),
        event_type=str(body["event_type"]),
        entity_key=body.get("entity_key"),
        document_id=UUID(str(document_id)) if document_id is not None else None,
        payload=body.get("payload", {}),
        attempts=0,
    )


async def process_message(
    worker_connection: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    queue_msg_id: int,
    body: Mapping[str, Any],
    handlers: EventHandlerRegistry,
    jobs: JobRegistry,
) -> None:
    """Execute one queue message: archive, requeue with backoff, or dead-letter.

    Requeues send the new message before archiving the old one: a crash in
    between redelivers both copies, and the delivery row keeps that safe.
    """
    try:
        is_job = "handler" in body and "event_type" not in body
        if is_job:
            UUID(str(body["tenant_id"]))
        else:
            _parse_event(body)
    except (KeyError, ValueError) as exc:
        logger.warning("malformed body on %s; archiving: %s", queue, exc)
        await job_queue.archive(worker_connection, queue, queue_msg_id)
        return
    if is_job:
        await _process_job_message(
            worker_connection,
            engine_pool,
            queue=queue,
            queue_msg_id=queue_msg_id,
            body=body,
            jobs=jobs,
        )
        return
    await _process_event_message(
        worker_connection,
        engine_pool,
        queue=queue,
        queue_msg_id=queue_msg_id,
        body=body,
        handlers=handlers,
    )


async def _process_event_message(
    worker_connection: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    queue_msg_id: int,
    body: Mapping[str, Any],
    handlers: EventHandlerRegistry,
) -> None:
    event = _parse_event(body)
    attempts_map: dict[str, int] = dict(body.get("attempts", {}))
    entries = handlers.handlers_for(event.event_type)
    if not entries:
        logger.info("no handlers for %s; archiving", event.event_type)
        await job_queue.archive(worker_connection, queue, queue_msg_id)
        return
    retry_bodies: list[tuple[str, float]] = []
    for spec, fn in entries:
        handler_name = f"{fn.__module__}.{fn.__qualname__}"
        event_attempts = attempts_map.get(handler_name, 0)
        attempt = WorkerEvent(
            event_id=event.event_id,
            tenant_id=event.tenant_id,
            event_type=event.event_type,
            entity_key=event.entity_key,
            document_id=event.document_id,
            payload=event.payload,
            attempts=event_attempts,
        )
        policy = RetryPolicy(
            max_attempts=spec.max_attempts,
            base_delay_seconds=spec.base_delay_seconds,
            max_delay_seconds=spec.max_delay_seconds,
            backoff=spec.backoff,
        )
        outcome = await run_event_handler(
            engine_pool,
            handler_name=handler_name,
            fn=fn,
            event=attempt,
            policy=policy,
            timeout_seconds=spec.timeout_seconds,
        )
        if outcome.disposition == "retry":
            retry_bodies.append((handler_name, outcome.delay_seconds))
        elif outcome.disposition == "dead":
            await _file_dead_letter(
                worker_connection,
                queue=queue,
                handler=handler_name,
                tenant_id=event.tenant_id,
                event_id=event.event_id,
                message=body,
                attempts=event_attempts + 1,
                last_error=outcome.last_error
                or f"handler {handler_name} exhausted {policy.max_attempts} attempts",
            )
    if retry_bodies:
        # Other handlers already finished will claim-skip on redelivery.
        attempts_map.update({name: attempts_map.get(name, 0) + 1 for name, _ in retry_bodies})
        delay = max(delay for _, delay in retry_bodies)
        new_body = dict(body)
        new_body["attempts"] = attempts_map
        await job_queue.send(worker_connection, queue, new_body, delay_seconds=int(delay))
    await job_queue.archive(worker_connection, queue, queue_msg_id)


async def _process_job_message(
    worker_connection: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    queue_msg_id: int,
    body: Mapping[str, Any],
    jobs: JobRegistry,
) -> None:
    handler_name = str(body["handler"])
    try:
        spec, fn = jobs.get(handler_name)
    except UnknownJobError:
        logger.warning("unknown job %s; archiving", handler_name)
        await job_queue.archive(worker_connection, queue, queue_msg_id)
        return
    attempts_made = int(body.get("attempts", 0))
    raw_event_id = body.get("event_id")
    event_id = UUID(str(raw_event_id)) if raw_event_id is not None else None
    policy = spec.retry_policy
    outcome = await run_job_handler(
        engine_pool,
        handler_name=handler_name,
        fn=fn,
        tenant_id=UUID(str(body["tenant_id"])),
        event_id=event_id,
        payload=body.get("payload", {}),
        attempts_made=attempts_made,
        policy=policy,
        timeout_seconds=spec.timeout_seconds,
        transaction=spec.transaction,
    )
    if outcome.disposition == "retry":
        new_body = dict(body)
        new_body["attempts"] = attempts_made + 1
        await job_queue.send(
            worker_connection, queue, new_body, delay_seconds=int(outcome.delay_seconds)
        )
    elif outcome.disposition == "dead":
        await _file_dead_letter(
            worker_connection,
            queue=queue,
            handler=handler_name,
            tenant_id=UUID(str(body["tenant_id"])),
            event_id=event_id,
            message=body,
            attempts=attempts_made + 1,
            last_error=outcome.last_error
            or f"job {handler_name} exhausted {policy.max_attempts} attempts",
        )
    await job_queue.archive(worker_connection, queue, queue_msg_id)
    _raise_if_cancelled()  # a commit that outlasted the shutdown's cancellation


async def consume_queue(
    worker_pool: asyncpg.Pool,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    handlers: EventHandlerRegistry,
    jobs: JobRegistry,
    schedules: ScheduleRegistry | None = None,
    batch_size: int = 10,
    visibility_timeout_seconds: int = VISIBILITY_TIMEOUT_SECONDS,
    stop_event: asyncio.Event,
) -> None:
    """Read ``queue`` until ``stop_event`` is set, executing every message.

    Once it is set, the message in hand finishes and no other is started: the
    rest of a claimed batch is released back to the queue.
    """
    del schedules  # jobs and schedules share the job registry; nothing queue-specific.
    while not stop_event.is_set():
        claimed = 0
        try:
            async with worker_pool.acquire() as connection:
                rows = await job_queue.read(
                    connection, queue, vt=visibility_timeout_seconds, qty=batch_size
                )
                claimed = len(rows)
                await _consume_batch(
                    connection,
                    engine_pool,
                    rows,
                    queue=queue,
                    handlers=handlers,
                    jobs=jobs,
                    stop_event=stop_event,
                )
        except asyncio.CancelledError:
            if _cancel_requested():
                raise
            # Ending here would stop this queue while the worker looks healthy.
            logger.exception("unrequested CancelledError while consuming %s; carrying on", queue)
            claimed = 0  # wait a moment before the next read
        if not claimed:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=1.0)


async def _consume_batch(
    connection: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    rows: Sequence[job_queue.QueueMessage],
    *,
    queue: str,
    handlers: EventHandlerRegistry,
    jobs: JobRegistry,
    stop_event: asyncio.Event,
) -> None:
    """Execute the claimed ``rows`` in order; release those never started."""
    started = 0
    try:
        for row in rows:
            if stop_event.is_set():
                break
            started += 1
            try:
                body = json.loads(row.message or "")
            except (TypeError, ValueError):
                logger.warning("unparseable body on %s; archiving", queue)
                await job_queue.archive(connection, queue, row.msg_id)
                continue
            try:
                await process_message(
                    connection,
                    engine_pool,
                    queue=queue,
                    queue_msg_id=row.msg_id,
                    body=body,
                    handlers=handlers,
                    jobs=jobs,
                )
            except Exception as exc:
                # Never let one poison message kill the consumer; the
                # message stays visible for redelivery after vt expiry.
                logger.exception("runner bug on %s: %s", queue, exc)
    finally:
        # Also when the message in hand was cancelled at the end of the grace period.
        await _release(connection, queue, rows[started:])


async def _release(
    connection: asyncpg.Connection, queue: str, rows: Sequence[job_queue.QueueMessage]
) -> None:
    """Hand claimed, unstarted messages back; on failure their lease runs out instead."""
    if not rows:
        return
    try:
        released = await job_queue.release(connection, queue, rows)
    except Exception:
        logger.warning("could not release %d message(s) on %s", len(rows), queue, exc_info=True)
    else:
        logger.info("released %d unstarted message(s) on %s", released, queue)


async def run_forever_runner(
    settings: RunnerSettings | None = None,
    *,
    handlers: EventHandlerRegistry | None = None,
    jobs: JobRegistry | None = None,
    stop_event: asyncio.Event,
    watch: Callable[[asyncio.Task[None]], None],
) -> None:
    """Consume every queue with its own pool until ``stop_event`` is set.

    Separate pools per queue (``ARCHITECTURE.md`` §13.3): a slow ``long``
    job cannot starve ``events``. Handler transactions share one engine
    pool regardless of queue. ``watch`` sees every consumer task, so a crash
    is reported even while another consumer's handler keeps the group open.
    """
    from erp_core.events import get_event_handlers
    from erp_core.jobs import get_jobs

    resolved = settings or RunnerSettings()
    resolved_handlers = handlers if handlers is not None else get_event_handlers()
    resolved_jobs = jobs if jobs is not None else get_jobs()
    dsn = resolved.database_url.get_secret_value()
    # Handler transactions get their own pool, so a busy queue's consumers
    # never starve the jobs of a connection (one role, two pools).
    engine_pool = await asyncpg.create_pool(
        dsn,
        min_size=1,
        max_size=resolved.pool_max_size,
        statement_cache_size=0,
        connection_class=CheckedConnection,
    )
    queue_pools: dict[str, asyncpg.Pool] = {}
    try:
        # The kernel hooks that follow the catalog (document rules, #358),
        # before the first job; job transactions re-check them.
        async with engine_pool.acquire() as connection:
            await ensure_catalog_hooks(connection)
        for queue in resolved.queues:
            queue_pools[queue] = await asyncpg.create_pool(
                dsn,
                min_size=1,
                max_size=resolved.pool_max_size,
                statement_cache_size=0,
                connection_class=CheckedConnection,
            )
        logger.info("job runner started", extra={"queues": resolved.queues})
        async with asyncio.TaskGroup() as group:
            for queue, pool in queue_pools.items():
                consumer = group.create_task(
                    consume_queue(
                        pool,
                        engine_pool,
                        queue=queue,
                        handlers=resolved_handlers,
                        jobs=resolved_jobs,
                        batch_size=resolved.message_batch_size,
                        visibility_timeout_seconds=resolved.visibility_timeout_seconds,
                        stop_event=stop_event,
                    ),
                    name=f"consumer-{queue}",
                )
                watch(consumer)
    finally:
        for pool in queue_pools.values():
            await pool.close()
        await engine_pool.close()
        logger.info("job runner stopped")


def scheduled_tick_id(schedule: str, tenant_id: UUID, fire_time: datetime) -> UUID:
    """Deterministic ``event_id`` for one schedule tick: exactly-once per tick."""
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"erp:schedule:{schedule}:{tenant_id}:{fire_time.isoformat()}"
    )


def utcnow() -> datetime:
    """Timezone-aware now for schedule math."""
    return datetime.now(UTC)
