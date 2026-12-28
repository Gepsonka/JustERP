"""Job and event-handler runtime (issue #30, ``ARCHITECTURE.md`` §10.5, §13.3).

The dispatcher moves outbox rows to the queue transport; this module runs the other half:
per-queue consumer pools read messages and execute handlers inside engine
transactions (a connection scoped to the message's tenant).

Message bodies come in two shapes. Outbox events keep the dispatcher's
flat shape (``event_type`` present); direct job enqueues carry ``handler``::

    event: {"event_id", "tenant_id", "event_type", "entity_key",
            "document_id", "attempts"?: {handler: int}}
    job:   {"handler", "tenant_id", "payload": {"args", "kwargs"},
            "event_id"?, "attempts"?: int}

An event's payload is not in the message: a handler's transaction reads it from
the outbox (:func:`_with_payload`), so no copy of a record outlives an
anonymization in a queue. A handler that ran while there was one may have stored
old values; its work is undone and done again (issue #568). A job message must
carry ids only, for the same reason.

Delivery is at least once. A claimed message is leased: the claim is checked
before each message starts and the lease is renewed while its handlers run, so
two workers run the same message only when a worker dies, blocks its event loop
or loses the database for longer than the lease (:class:`Lease`). A queue
connection that breaks is replaced (:class:`QueueConnection`).

Idempotency is keyed by ``event_id``: the ``(tenant, handler, event)``
delivery row is inserted in the same transaction as the handler's side
effects, so a redelivered message finds the row and skips its side
effects. Jobs carry an ``event_id`` when the enqueue is naturally
idempotent (the scheduler sets a deterministic one per tick); without
one the handler runs unguarded and must be idempotent on business keys.

Retries use exponential backoff with full jitter
(:func:`erp_core.jobs.retry_delay_seconds`): the failed message is
archived and re-sent with ``delay_seconds``. Exhausted messages land in
``events.dead_letters`` with the last error, without row values
(:mod:`erp_core.error_text`).

A handler that outlives its timeout is cancelled. One that ignores that for
:data:`CANCEL_SECONDS` is abandoned: Python cannot kill it, so it keeps running
without a database connection while the queue goes on.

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
import math
import time
import uuid
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

if TYPE_CHECKING:
    from erp_core.modules.features import FeaturesView
    from erp_core.services import ServiceRegistry

import asyncpg
from erp_core import queue as job_queue
from erp_core.child_process import child_places
from erp_core.data import NOW, TenantConnection, insert, update, upsert
from erp_core.data.connection import REFUSAL_SECONDS
from erp_core.db import (
    DEFAULT_DATABASE_URL,
    CheckedConnection,
    EngineTransaction,
    NoFreeConnectionError,
    cancel_requested,
    engine_transaction_for_job,
)
from erp_core.error_text import error_text, error_traceback
from erp_core.events import EventHandlerRegistry, TryLaterError, WorkerEvent
from erp_core.jobs import (
    JobRegistry,
    RetryPolicy,
    ScheduleRegistry,
    UnknownJobError,
    retry_delay_seconds,
)
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from erp_core.kernel.erasures import ANY_RECORD, erasures_so_far, no_erasure_since
from erp_core.kernel.record_copies import ERROR_REMOVED
from erp_core.kernel.schema.writes import kernel_table
from erp_core.tables import DEAD_LETTERS
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_worker.places import Places, run_in_places

logger = logging.getLogger(__name__)

#: The queue of slow jobs, several of which run at once.
LONG_QUEUE: Final = "long"

#: How long a claimed message stays invisible to other workers. The lease is
#: renewed while its handlers run, so this is how soon the message of a dead
#: worker is delivered again, not a limit on the handlers.
VISIBILITY_TIMEOUT_SECONDS: Final[int] = 60

#: How long a handler may take to clean up once its timeout cancelled it.
CANCEL_SECONDS: Final = 10.0
#: How long the connection of a handler that did not may take to close.
CLOSE_SECONDS: Final = 5.0
#: How long a handler transaction waits for a connection of the engine pool.
ACQUIRE_SECONDS: Final = 30.0
#: Pause before a handler runs again because records were anonymized meanwhile.
ERASURE_PAUSE_SECONDS: Final = 5.0
#: Pause before the outcome of a message is written again after a lost connection.
SETTLE_PAUSE_SECONDS: Final = 1.0

#: Advisory lock key for scheduler leadership (``pg_try_advisory_lock``).
SCHEDULER_LOCK_KEY: Final[int] = 939472

HANDLER_DELIVERIES: Final = kernel_table("events.handler_deliveries")


class RunnerSettings(BaseSettings):
    """Worker runtime settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix="WORKER_")

    database_url: SecretStr = Field(
        default=SecretStr(DEFAULT_DATABASE_URL), validation_alias="DATABASE_URL"
    )
    queues: tuple[str, ...] = Field(default=("events", "default", "long"))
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
    #: How many attempts at this event or job have failed.
    attempts: int = 0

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


class HandlerTimeoutError(TimeoutError):
    """A handler was still running when its timeout ended."""


@dataclass(slots=True)
class DetachedContext:
    """What a ``transaction=False`` job receives: the tenant, no connection.

    The job waits for other servers without holding a database connection and
    opens a short engine transaction whenever it reads or writes.
    """

    tenant_id: UUID
    event_id: UUID | None
    engine_pool: asyncpg.Pool
    _open: set[TenantConnection] = field(default_factory=set, init=False, repr=False)
    _abandoned: bool = field(default=False, init=False, repr=False)

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[HandlerContext]:
        """One tenant-scoped engine transaction, committed when the block ends."""
        await self._refuse_if_abandoned()
        connection: TenantConnection | None = None
        try:
            async with engine_transaction_for_job(
                tenant_id=self.tenant_id, pool=self.engine_pool, acquire_timeout=ACQUIRE_SECONDS
            ) as tx:
                await self._refuse_if_abandoned()  # while it waited for the connection
                connection = tx.connection
                self._open.add(connection)
                yield HandlerContext(
                    tenant_id=self.tenant_id, event_id=self.event_id, connection=tx.connection
                )
        finally:
            if connection is not None:
                self._open.discard(connection)

    async def abandon(self) -> None:
        """Take the database from a job that will not stop (issue #403)."""
        self._abandoned = True
        await _close(self._open)

    async def _refuse_if_abandoned(self) -> None:
        if self._abandoned:
            # A job that ignores this as well must not spin the event loop.
            await asyncio.sleep(REFUSAL_SECONDS)
            raise HandlerTimeoutError("the job timed out and may open no more transactions")


async def _close(connections: Iterable[TenantConnection]) -> None:
    """Take the connections from an abandoned handler and close them.

    That rolls its work back. Unlike ``terminate()``, closing also ends the
    statement the handler waits for.
    """

    async def close(connection: asyncpg.Connection) -> None:
        with contextlib.suppress(asyncpg.InterfaceError, asyncpg.PostgresError, OSError):
            await connection.close(timeout=CLOSE_SECONDS)

    # All of them first: the handler runs on while they close.
    taken = [connection.take_away() for connection in connections]
    await asyncio.gather(*map(close, taken))


@dataclass(frozen=True, slots=True)
class HandlerOutcome:
    """How one handler attempt resolved (drives archive vs requeue)."""

    disposition: Literal["ok", "skipped_done", "skipped_inflight", "retry", "later", "dead"]
    delay_seconds: float = 0.0
    last_error: str = ""
    #: The tenant's anonymizations when a failed handler started; ``None`` if it never did.
    erasures_before: int | None = None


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
    erasures_before: int | None,
) -> None:
    """Record an exhausted message for ops triage (``events.dead_letters``).

    The error may quote any record the handler read, so the next anonymization
    empties it, and after one that came since the handler started it is not stored.
    """
    if erasures_before is not None and not await no_erasure_since(
        connection, tenant_id=tenant_id, before=erasures_before
    ):
        last_error = ERROR_REMOVED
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
            "records": [ANY_RECORD],
        },
        tenant_id=tenant_id,
    )


async def _with_payload(
    connection: asyncpg.Connection, event: WorkerEvent
) -> tuple[WorkerEvent, int]:
    """``event`` with its payload, and how many anonymizations the tenant has had by then.

    Read together: whatever came first, the handler gets no old values under a new count.
    """
    row = await connection.fetchrow(
        "SELECT coalesce(e.erasures, 0) AS erasures, o.id, o.payload, o.records, o.emptied_at"
        " FROM core.tenant AS t"
        " LEFT JOIN core.tenant_erasures AS e ON e.tenant_id = t.id"
        " LEFT JOIN events.outbox AS o ON o.tenant_id = t.id AND o.id = $2"
        " WHERE t.id = $1",
        event.tenant_id,
        event.event_id,
    )
    if row is None or row["id"] is None:
        return replace(event, emptied=True), 0 if row is None else row["erasures"]
    return replace(
        event,
        payload=json.loads(row["payload"]),
        records=tuple(row["records"]),
        emptied=row["emptied_at"] is not None,
    ), row["erasures"]


def _raise_if_cancelled() -> None:
    """Keep a cancelled attempt cancelled, whatever the handler made of it.

    Shutdown cancels work that outlives its grace period (issue #396). A
    handler that swallows the cancellation, or raises something else on the
    way out, must neither commit nor count as a failed attempt: the
    transaction rolls back and the message stays queued.
    """
    if cancel_requested():
        raise asyncio.CancelledError


#: Handlers that ignored their cancellation: the event loop holds its tasks weakly.
_abandoned: Final[set[asyncio.Task[object]]] = set()


async def _run_handler(
    call: Coroutine[Any, Any, object],
    timeout_seconds: float,
    *,
    name: str,
    on_abandon: Callable[[], Awaitable[None]],
) -> None:
    """Run one handler call in a task of its own, bounded by its timeout.

    Cancelling the consumer still cancels the handler. The other way round it
    does not: a handler that cancels "the current task", or leaves a cancel
    request behind, affects its own attempt and never the consumer's.

    A timed-out handler has failed, whatever it makes of the cancellation. One
    that keeps running is abandoned (issue #403): ``on_abandon`` closes its
    connections, which rolls its work back and refuses what it does there later.
    """
    task = asyncio.create_task(call)
    try:
        await _time_out(task, timeout_seconds)
        if task.done():
            task.result()
            _raise_if_cancelled()
            return
        task.cancel()
        await asyncio.wait({task}, timeout=CANCEL_SECONDS)
    except asyncio.CancelledError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    if task.done():
        cause = None if task.cancelled() else task.exception()
        raise HandlerTimeoutError(f"timed out after {timeout_seconds}s") from cause
    _abandon(task, name)
    await on_abandon()
    raise HandlerTimeoutError(f"timed out after {timeout_seconds}s and ignored its cancellation")


async def _time_out(task: asyncio.Task[object], seconds: float) -> None:
    """Wait for ``task`` or its timeout (tests end it on an event instead)."""
    await asyncio.wait({task}, timeout=seconds)


def _abandon(task: asyncio.Task[object], name: str) -> None:
    """Let go of a handler that will not stop; say so now and when it ends."""
    logger.error(
        "%s ignored the cancellation at its timeout and is still running; the queue goes on"
        " without it, and only a restart of the worker stops it",
        name,
    )

    def ended(task: asyncio.Task[object]) -> None:
        _abandoned.discard(task)
        if not task.cancelled():
            task.exception()  # marks it as seen: its attempt has already failed
        logger.warning("%s, abandoned after its timeout, has ended", name)

    _abandoned.add(task)
    task.add_done_callback(ended)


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


def _failed_attempt(
    name: str,
    exc: BaseException,
    policy: RetryPolicy,
    failed_attempt: int,
    *,
    erasures_before: int | None,
) -> HandlerOutcome:
    """Log a failed attempt and decide what follows, both without row values.

    Being asked to come back later is not a failure (:class:`TryLaterError`).
    """
    if isinstance(exc, TryLaterError):
        _raise_if_cancelled()
        logger.info("%s %s", name, exc)
        return HandlerOutcome(disposition="later", delay_seconds=exc.seconds)
    if isinstance(exc, HandlerTimeoutError):
        text = str(exc)
        logger.warning("%s failed: %s", name, text)
    else:
        text = error_text(exc)
        logger.warning("%s failed: %s\n%s", name, text, error_traceback(exc))
    outcome = _retry_or_dead(policy, failed_attempt, text)
    return replace(outcome, erasures_before=erasures_before)


async def _undo_after_erasure(
    connection: asyncpg.Connection, event: WorkerEvent, *, before: int
) -> None:
    """Have the handler run again if it may have stored values that were anonymized meanwhile."""
    if not event.records or event.emptied:
        return  # it had none
    if not await no_erasure_since(connection, tenant_id=event.tenant_id, before=before):
        raise TryLaterError(ERASURE_PAUSE_SECONDS)


async def run_event_handler(
    engine_pool: asyncpg.Pool,
    *,
    handler_name: str,
    fn: Callable[..., Any],
    event: WorkerEvent,
    policy: RetryPolicy,
    timeout_seconds: float,
    from_outbox: bool = False,
) -> HandlerOutcome:
    """Run one ``@on_event`` handler in the event's tenant context.

    The delivery row and the side effects commit atomically; a redelivery
    then finds the row and skips. Concurrent execution finds an unfinished
    row and skips (the in-flight attempt owns the outcome).

    ``from_outbox`` reads the payload, which no message has. If the payload holds
    values of records and there was an anonymization before the handler is done,
    the attempt is undone and made again later, and does not count.
    """
    name = f"handler {handler_name} for event {event.event_id}"

    async def _invoke(tx: EngineTransaction, event: WorkerEvent) -> None:
        ctx = HandlerContext(
            tenant_id=event.tenant_id,
            event_id=event.event_id,
            connection=tx.connection,
            attempts=event.attempts,
        )
        await _run_handler(
            fn(event, ctx),
            timeout_seconds,
            name=name,
            on_abandon=lambda: _close([tx.connection]),
        )

    erasures: int | None = None
    try:
        async with engine_transaction_for_job(
            tenant_id=event.tenant_id, pool=engine_pool, acquire_timeout=ACQUIRE_SECONDS
        ) as tx:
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
            if from_outbox:
                event, erasures = await _with_payload(tx.connection, event)
            else:
                erasures = await erasures_so_far(tx.connection, tenant_id=event.tenant_id)
            await _invoke(tx, event)
            await update(
                tx.connection,
                HANDLER_DELIVERIES,
                (handler_name, event.event_id),
                {"finished_at": NOW},
            )
            if from_outbox:
                await _undo_after_erasure(tx.connection, event, before=erasures)
    except NoFreeConnectionError:
        raise  # the handler never started: the caller gives the message back
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, asyncio.CancelledError) and cancel_requested():
            raise
        return _failed_attempt(name, exc, policy, event.attempts + 1, erasures_before=erasures)
    return HandlerOutcome(disposition="ok")


async def _run_detached(
    ctx: DetachedContext,
    call: Coroutine[Any, Any, object],
    *,
    handler_name: str,
    name: str,
    attempts: int,
    timeout_seconds: float,
) -> HandlerOutcome:
    """Run a ``transaction=False`` job; its delivery is recorded when it is done."""
    await _run_handler(call, timeout_seconds, name=name, on_abandon=ctx.abandon)
    if ctx.event_id is not None:
        try:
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
        except NoFreeConnectionError as exc:
            # The work is done and its message goes: running it again is worse.
            logger.warning("%s is done, but not recorded as delivered: %s", name, exc)
    return HandlerOutcome(disposition="ok")


async def _before_detached(ctx: DetachedContext, handler_name: str) -> tuple[bool, int]:
    """Whether the job is done already, and how many anonymizations there were so far."""
    async with ctx.transaction() as tx:
        erasures = await erasures_so_far(tx.connection, tenant_id=ctx.tenant_id)
        finished = await tx.connection.fetchval(
            "SELECT finished_at FROM events.handler_deliveries"
            " WHERE tenant_id = $1 AND handler = $2 AND event_id = $3",
            ctx.tenant_id,
            handler_name,
            ctx.event_id,
        )
    return finished is not None, erasures


def _is_no_attempt(exc: BaseException, *, started: bool) -> bool:
    """Whether the message is to be left alone or given back, and nothing counted."""
    if isinstance(exc, asyncio.CancelledError):
        return cancel_requested()
    return isinstance(exc, NoFreeConnectionError) and not started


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

    name = f"job {handler_name} for tenant {tenant_id}"

    erasures: int | None = None

    async def _in_transaction(tx: EngineTransaction) -> HandlerOutcome:
        nonlocal erasures
        erasures = await erasures_so_far(tx.connection, tenant_id=tenant_id)
        if event_id is not None:
            claim = await _claim_delivery(
                tx.connection,
                tenant_id=tenant_id,
                handler=handler_name,
                event_id=event_id,
                attempts=attempts_made + 1,
            )
            if claim != "run":
                return HandlerOutcome(
                    disposition="skipped_done" if claim == "done" else "skipped_inflight"
                )
        ctx = HandlerContext(
            tenant_id=tenant_id,
            event_id=event_id,
            connection=tx.connection,
            attempts=attempts_made,
        )
        await _run_handler(
            fn(ctx, *args, **kwargs),
            timeout_seconds,
            name=name,
            on_abandon=lambda: _close([tx.connection]),
        )
        if event_id is not None:
            await update(
                tx.connection,
                HANDLER_DELIVERIES,
                (handler_name, event_id),
                {"finished_at": NOW},
            )
        return HandlerOutcome(disposition="ok")

    tx: EngineTransaction | None = None
    started = False
    try:
        if not transaction:
            detached = DetachedContext(
                tenant_id=tenant_id, event_id=event_id, engine_pool=engine_pool
            )
            delivered, erasures = await _before_detached(detached, handler_name)
            if delivered:
                return HandlerOutcome(disposition="skipped_done")
            started = True
            return await _run_detached(
                detached,
                fn(detached, *args, **kwargs),
                handler_name=handler_name,
                name=name,
                attempts=attempts_made + 1,
                timeout_seconds=timeout_seconds,
            )
        async with engine_transaction_for_job(
            tenant_id=tenant_id, pool=engine_pool, acquire_timeout=ACQUIRE_SECONDS
        ) as tx:
            started = True
            outcome = await _in_transaction(tx)
    except (Exception, asyncio.CancelledError) as exc:
        if _is_no_attempt(exc, started=started):
            if tx is not None and tx.committed:
                # Shutdown came during the commit, which went through: the
                # caller archives the message, or the job would run again.
                return HandlerOutcome(disposition="ok")
            raise
        return _failed_attempt(name, exc, policy, attempts_made + 1, erasures_before=erasures)
    return outcome


def _parse_event(body: Mapping[str, Any]) -> WorkerEvent:
    """The event a dispatcher's message names, without its payload."""
    document_id = body.get("document_id")
    return WorkerEvent(
        event_id=UUID(str(body["event_id"])),
        tenant_id=UUID(str(body["tenant_id"])),
        event_type=str(body["event_type"]),
        entity_key=body.get("entity_key"),
        document_id=UUID(str(document_id)) if document_id is not None else None,
        payload={},
        attempts=0,
    )


class QueueConnection:
    """A consumer's connection to its queue, replaced from ``pool`` when it breaks.

    A step that has no answer after ``step_seconds`` counts as broken too: a
    connection can die without anybody being told.
    """

    def __init__(
        self,
        connection: asyncpg.Connection,
        *,
        pool: asyncpg.Pool | None = None,
        step_seconds: float | None = None,
    ) -> None:
        self.current = connection
        self._pool = pool
        self._step_seconds = step_seconds

    async def run[T](self, step: Callable[[asyncpg.Connection], Awaitable[T]]) -> T:
        """Run ``step``, and once more on a fresh connection when this one broke.

        The first try may have gone through all the same, so ``step`` must be
        safe to repeat.
        """
        try:
            return await self._attempt(step)
        except Exception as exc:
            if self._pool is None or not self.is_closed():
                raise
            logger.warning("lost a queue connection (%s); opening another", error_text(exc))
        self.current = await self._pool.acquire(timeout=self._step_seconds)
        return await self._attempt(step)

    def is_closed(self) -> bool:
        """Whether the connection broke and no other could be opened yet."""
        try:
            return bool(self.current.is_closed())
        except asyncpg.InterfaceError:  # the pool has taken the broken one back
            return True

    async def _attempt[T](self, step: Callable[[asyncpg.Connection], Awaitable[T]]) -> T:
        if self._step_seconds is None:
            return await step(self.current)
        # Cancelling the step instead would wait for the dead server in turn.
        limit = asyncio.get_running_loop().call_later(self._step_seconds, _cut, self.current)
        try:
            return await step(self.current)
        finally:
            limit.cancel()


def _cut(connection: asyncpg.Connection) -> None:
    with contextlib.suppress(asyncpg.InterfaceError):
        connection.terminate()


@contextlib.asynccontextmanager
async def _queue_connection(
    pool: asyncpg.Pool, *, lease_seconds: int
) -> AsyncIterator[QueueConnection]:
    """One connection of ``pool`` for a batch, or the ones that replaced it."""
    # A renewal starts a third into the lease. A dead connection, a new one and
    # the second try then still fit into the rest.
    connection = QueueConnection(await pool.acquire(), pool=pool, step_seconds=lease_seconds / 5)
    try:
        yield connection
    finally:
        await pool.release(connection.current)


@dataclass(slots=True)
class Lease:
    """The claim on one message, over the consumer's own connection.

    Nothing marks a message as running but its lease. The consumer renews it
    before the message starts, which also tells whether the message is still
    its own (the ones before it in the batch may have taken long), and while the
    handlers run, whose timeouts are usually longer than the lease.
    """

    connection: QueueConnection
    queue: str
    message: job_queue.QueueMessage
    seconds: int
    #: When it runs out, on the monotonic clock; known once it was renewed.
    ends_at: float = -math.inf

    async def renew(self) -> bool:
        """Start the lease again; ``False`` when another worker has the message."""
        return await self.connection.run(self.still_ours)

    async def still_ours(self, connection: asyncpg.Connection) -> bool:
        """:meth:`renew` as a step on ``connection``, which locks the message."""
        now = time.monotonic()
        ours = await job_queue.extend(connection, self.queue, self.message, vt=self.seconds)
        if ours:
            self.ends_at = now + self.seconds
        return ours

    @contextlib.asynccontextmanager
    async def held(self) -> AsyncIterator[None]:
        """Renew the lease until the block ends, which must not use the connection itself."""
        finished = asyncio.Event()
        renewing = asyncio.create_task(self._keep_renewing(finished))
        try:
            yield
        finally:
            finished.set()
            await renewing  # the connection is idle again

    async def _keep_renewing(self, finished: asyncio.Event) -> None:
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(finished.wait(), timeout=self.seconds / 3)
                return
            try:
                if not await self.renew():
                    logger.warning(
                        "message %d on %s was claimed by another worker while its handler runs"
                        " here: it may run twice",
                        self.message.msg_id,
                        self.queue,
                    )
                    return
            except Exception:
                logger.warning(
                    "could not renew the lease of message %d on %s; trying again",
                    self.message.msg_id,
                    self.queue,
                    exc_info=True,
                )


async def process_message(
    worker_connection: asyncpg.Connection | QueueConnection,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    queue_msg_id: int,
    body: Mapping[str, Any],
    handlers: EventHandlerRegistry,
    jobs: JobRegistry,
    lease: Lease | None = None,
) -> None:
    """Execute one queue message: archive, requeue with backoff, or dead-letter.

    The message is archived in one transaction with what replaces it, so a
    crash never leaves two copies. ``lease`` is renewed while handlers run.
    """
    if not isinstance(worker_connection, QueueConnection):
        worker_connection = QueueConnection(worker_connection)
    try:
        is_job = "handler" in body and "event_type" not in body
        if is_job:
            UUID(str(body["tenant_id"]))
        else:
            _parse_event(body)
    except (KeyError, ValueError) as exc:
        logger.warning("malformed body on %s; archiving: %s", queue, exc)
        await _archive(worker_connection, queue, queue_msg_id)
        return
    if is_job:
        await _process_job_message(
            worker_connection,
            engine_pool,
            queue=queue,
            queue_msg_id=queue_msg_id,
            body=body,
            jobs=jobs,
            lease=lease,
        )
        return
    await _process_event_message(
        worker_connection,
        engine_pool,
        queue=queue,
        queue_msg_id=queue_msg_id,
        body=body,
        handlers=handlers,
        lease=lease,
    )


@dataclass(frozen=True, slots=True)
class _DeadLetter:
    handler: str
    tenant_id: UUID
    event_id: UUID | None
    attempts: int
    last_error: str
    erasures_before: int | None


async def _archive(connection: QueueConnection, queue: str, queue_msg_id: int) -> None:
    await connection.run(lambda current: job_queue.archive(current, queue, queue_msg_id))


async def _settle(
    connection: QueueConnection,
    *,
    queue: str,
    queue_msg_id: int,
    body: Mapping[str, Any],
    lease: Lease | None,
    dead_letters: Sequence[_DeadLetter] = (),
    retry_body: Mapping[str, Any] | None = None,
    retry_delay: float = 0.0,
) -> None:
    """Archive a message together with its dead letters and its next attempt.

    Another worker may have claimed the message meanwhile, because the lease ran
    out here. What was done here is done, so a success archives the message all
    the same: the other worker then does not start it, or finds it gone at its
    own end. A failure changes nothing: the outcome is the other worker's.

    While the database is away this tries again until the lease has run out.
    After that the message may be running elsewhere, and is delivered again.
    """
    failed = bool(dead_letters) or retry_body is not None

    async def settle(current: asyncpg.Connection) -> None:
        async with current.transaction():
            if failed and lease is not None and not await lease.still_ours(current):
                logger.warning(
                    "message %d on %s is finished or claimed by another worker;"
                    " its failure here is not counted",
                    queue_msg_id,
                    queue,
                )
                return
            if not await job_queue.archive(current, queue, queue_msg_id):
                logger.warning("message %d on %s was already finished", queue_msg_id, queue)
                return
            for letter in dead_letters:
                await _file_dead_letter(
                    current,
                    queue=queue,
                    handler=letter.handler,
                    tenant_id=letter.tenant_id,
                    event_id=letter.event_id,
                    message=body,
                    attempts=letter.attempts,
                    last_error=letter.last_error,
                    erasures_before=letter.erasures_before,
                )
            if retry_body is not None:
                await job_queue.send(current, queue, retry_body, delay_seconds=int(retry_delay))

    while True:
        try:
            await connection.run(settle)
        except Exception as exc:
            ends_at = lease.ends_at if lease is not None else -math.inf
            if not connection.is_closed() or time.monotonic() >= ends_at:
                raise
            logger.warning(
                "could not write the outcome of message %d on %s (%s); trying again",
                queue_msg_id,
                queue,
                error_text(exc),
            )
            await asyncio.sleep(SETTLE_PAUSE_SECONDS)
        else:
            return


async def _process_event_message(
    worker_connection: QueueConnection,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    queue_msg_id: int,
    body: Mapping[str, Any],
    handlers: EventHandlerRegistry,
    lease: Lease | None,
) -> None:
    event = _parse_event(body)
    attempts_map: dict[str, int] = dict(body.get("attempts", {}))
    entries = handlers.handlers_for(event.event_type)
    if not entries:
        logger.info("no handlers for %s; archiving", event.event_type)
        await _archive(worker_connection, queue, queue_msg_id)
        return
    retry_bodies: list[tuple[str, float]] = []
    later: list[float] = []
    dead_letters: list[_DeadLetter] = []
    unstarted = False
    async with lease.held() if lease is not None else contextlib.nullcontext():
        for spec, fn in entries:
            handler_name = f"{fn.__module__}.{fn.__qualname__}"
            event_attempts = attempts_map.get(handler_name, 0)
            if event_attempts >= spec.max_attempts:
                continue  # dead-lettered; the message is back for another handler
            attempt = replace(event, attempts=event_attempts)
            policy = RetryPolicy(
                max_attempts=spec.max_attempts,
                base_delay_seconds=spec.base_delay_seconds,
                max_delay_seconds=spec.max_delay_seconds,
                backoff=spec.backoff,
            )
            try:
                outcome = await run_event_handler(
                    engine_pool,
                    handler_name=handler_name,
                    fn=fn,
                    event=attempt,
                    policy=policy,
                    timeout_seconds=spec.timeout_seconds,
                    from_outbox=True,
                )
            except NoFreeConnectionError as exc:
                if not retry_bodies and not dead_letters and not later:
                    raise  # nothing to count: the message goes back as it is
                logger.warning(
                    "handler %s for event %s was not started: %s", handler_name, event.event_id, exc
                )
                unstarted = True
                break
            if outcome.disposition == "retry":
                retry_bodies.append((handler_name, outcome.delay_seconds))
            elif outcome.disposition == "later":
                later.append(outcome.delay_seconds)
            elif outcome.disposition == "dead":
                dead_letters.append(
                    _DeadLetter(
                        handler=handler_name,
                        tenant_id=event.tenant_id,
                        event_id=event.event_id,
                        attempts=event_attempts + 1,
                        last_error=outcome.last_error,
                        erasures_before=outcome.erasures_before,
                    )
                )
    new_body: dict[str, Any] | None = None
    if retry_bodies or later or unstarted:
        # Handlers that finished will claim-skip on redelivery.
        failed = [name for name, _ in retry_bodies] + [letter.handler for letter in dead_letters]
        attempts_map.update({name: attempts_map.get(name, 0) + 1 for name in failed})
        new_body = {**body, "attempts": attempts_map}
    await _settle(
        worker_connection,
        queue=queue,
        queue_msg_id=queue_msg_id,
        body=body,
        lease=lease,
        dead_letters=dead_letters,
        retry_body=new_body,
        retry_delay=max((*(delay for _, delay in retry_bodies), *later), default=0.0),
    )


async def _process_job_message(
    worker_connection: QueueConnection,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    queue_msg_id: int,
    body: Mapping[str, Any],
    jobs: JobRegistry,
    lease: Lease | None,
) -> None:
    handler_name = str(body["handler"])
    try:
        spec, fn = jobs.get(handler_name)
    except UnknownJobError:
        logger.warning("unknown job %s; archiving", handler_name)
        await _archive(worker_connection, queue, queue_msg_id)
        return
    attempts_made = int(body.get("attempts", 0))
    tenant_id = UUID(str(body["tenant_id"]))
    raw_event_id = body.get("event_id")
    event_id = UUID(str(raw_event_id)) if raw_event_id is not None else None
    async with lease.held() if lease is not None else contextlib.nullcontext():
        outcome = await run_job_handler(
            engine_pool,
            handler_name=handler_name,
            fn=fn,
            tenant_id=tenant_id,
            event_id=event_id,
            payload=body.get("payload", {}),
            attempts_made=attempts_made,
            policy=spec.retry_policy,
            timeout_seconds=spec.timeout_seconds,
            transaction=spec.transaction,
        )
    new_body: dict[str, Any] | None = None
    dead_letters: list[_DeadLetter] = []
    if outcome.disposition == "retry":
        new_body = {**body, "attempts": attempts_made + 1}
    elif outcome.disposition == "later":
        new_body = dict(body)
    elif outcome.disposition == "dead":
        dead_letters.append(
            _DeadLetter(
                handler=handler_name,
                tenant_id=tenant_id,
                event_id=event_id,
                attempts=attempts_made + 1,
                last_error=outcome.last_error,
                erasures_before=outcome.erasures_before,
            )
        )
    await _settle(
        worker_connection,
        queue=queue,
        queue_msg_id=queue_msg_id,
        body=body,
        lease=lease,
        dead_letters=dead_letters,
        retry_body=new_body,
        retry_delay=outcome.delay_seconds,
    )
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
            async with _queue_connection(
                worker_pool, lease_seconds=visibility_timeout_seconds
            ) as connection:
                rows = await job_queue.read(
                    connection.current, queue, vt=visibility_timeout_seconds, qty=batch_size
                )
                claimed = len(rows)
                await _consume_batch(
                    connection,
                    engine_pool,
                    rows,
                    queue=queue,
                    handlers=handlers,
                    jobs=jobs,
                    lease_seconds=visibility_timeout_seconds,
                    stop_event=stop_event,
                )
        except asyncio.CancelledError:
            if cancel_requested():
                raise
            # Ending here would stop this queue while the worker looks healthy.
            logger.exception("unrequested CancelledError while consuming %s; carrying on", queue)
            claimed = 0  # wait a moment before the next read
        if not claimed:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=1.0)


async def consume_in_places(
    worker_pool: asyncpg.Pool,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    jobs: JobRegistry,
    number: int,
    visibility_timeout_seconds: int = VISIBILITY_TIMEOUT_SECONDS,
    stop_event: asyncio.Event,
) -> None:
    """Consume ``queue`` like :func:`consume_queue`, several jobs at once (:mod:`.places`)."""

    async def claim(skip: Collection[str]) -> job_queue.QueueMessage | None:
        async with worker_pool.acquire() as connection:
            return await job_queue.claim_in_turn(
                connection, queue, vt=visibility_timeout_seconds, skip=skip
            )

    async def run(message: job_queue.QueueMessage) -> None:
        async with _queue_connection(
            worker_pool, lease_seconds=visibility_timeout_seconds
        ) as connection:
            await _consume_batch(
                connection,
                engine_pool,
                [message],
                queue=queue,
                handlers=EventHandlerRegistry(),
                jobs=jobs,
                lease_seconds=visibility_timeout_seconds,
                stop_event=stop_event,
            )

    await run_in_places(Places(jobs, queue, number), claim=claim, run=run, stop_event=stop_event)


async def _consume_batch(
    connection: QueueConnection,
    engine_pool: asyncpg.Pool,
    rows: Sequence[job_queue.QueueMessage],
    *,
    queue: str,
    handlers: EventHandlerRegistry,
    jobs: JobRegistry,
    lease_seconds: int,
    stop_event: asyncio.Event,
) -> None:
    """Execute the claimed ``rows`` in order; release those never started."""
    started = 0
    try:
        for index, row in enumerate(rows):
            if stop_event.is_set():
                break
            lease = Lease(connection, queue, row, lease_seconds)
            try:
                still_ours = await lease.renew()
                started = index + 1
                if not still_ours:
                    logger.info(
                        "message %d on %s went to another worker; skipping", row.msg_id, queue
                    )
                    continue
                try:
                    body = json.loads(row.message or "")
                except (TypeError, ValueError):
                    logger.warning("unparseable body on %s; archiving", queue)
                    await _archive(connection, queue, row.msg_id)
                    continue
                await process_message(
                    connection,
                    engine_pool,
                    queue=queue,
                    queue_msg_id=row.msg_id,
                    body=body,
                    handlers=handlers,
                    jobs=jobs,
                    lease=lease,
                )
            except NoFreeConnectionError as exc:
                # Not the message's fault, and another worker may have one free.
                logger.warning("message %d on %s was not started: %s", row.msg_id, queue, exc)
                await _release(connection, queue, [row])
            except Exception:
                # Never let one poison message kill the consumer; the
                # message is delivered again when its lease runs out.
                logger.exception("runner bug on %s", queue)
    finally:
        # Also when the message in hand was cancelled at the end of the grace period.
        await _release(connection, queue, rows[started:])


async def _release(
    connection: QueueConnection, queue: str, rows: Sequence[job_queue.QueueMessage]
) -> None:
    """Hand claimed, unstarted messages back; on failure their lease runs out instead."""
    if not rows:
        return
    try:
        released = await connection.run(lambda current: job_queue.release(current, queue, rows))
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
    pool regardless of queue, with a connection more for each place of the
    ``long`` queue, the only one that runs several jobs at once. ``watch``
    sees every consumer task, so a crash is reported even while another
    consumer's handler keeps the group open.
    """
    from erp_core.events import get_event_handlers
    from erp_core.jobs import get_jobs

    resolved = settings or RunnerSettings()
    resolved_handlers = handlers if handlers is not None else get_event_handlers()
    resolved_jobs = jobs if jobs is not None else get_jobs()
    dsn = resolved.database_url.get_secret_value()
    places = child_places()
    in_places = places if LONG_QUEUE in resolved.queues else 0
    # Handler transactions get their own pool, so a busy queue's consumers
    # never starve the jobs of a connection (one role, two pools).
    engine_pool = await asyncpg.create_pool(
        dsn,
        min_size=1,
        max_size=resolved.pool_max_size + in_places,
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
                # On ``long`` each job holds one, and so does looking for the next.
                max_size=resolved.pool_max_size + (in_places if queue == LONG_QUEUE else 0),
                statement_cache_size=0,
                connection_class=CheckedConnection,
            )
        logger.info("job runner started", extra={"queues": resolved.queues})
        async with asyncio.TaskGroup() as group:
            for queue, pool in queue_pools.items():
                if queue == LONG_QUEUE:
                    consume = consume_in_places(
                        pool,
                        engine_pool,
                        queue=queue,
                        jobs=resolved_jobs,
                        number=places,
                        visibility_timeout_seconds=resolved.visibility_timeout_seconds,
                        stop_event=stop_event,
                    )
                else:
                    consume = consume_queue(
                        pool,
                        engine_pool,
                        queue=queue,
                        handlers=resolved_handlers,
                        jobs=resolved_jobs,
                        batch_size=resolved.message_batch_size,
                        visibility_timeout_seconds=resolved.visibility_timeout_seconds,
                        stop_event=stop_event,
                    )
                consumer = group.create_task(consume, name=f"consumer-{queue}")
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
