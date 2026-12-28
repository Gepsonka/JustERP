"""Job and event-handler runtime (issue #30, ``ARCHITECTURE.md`` §10.5, §13.3).

The dispatcher moves outbox rows to the queue transport; this module runs the other half:
per-queue consumer pools read messages and execute handlers inside engine
transactions (a connection scoped to the message's tenant).

Message bodies come in two shapes. Outbox events keep the dispatcher's
flat shape (``event_type`` present); direct job enqueues carry ``handler``::

    event: {"event_id", "tenant_id", "event_type", "entity_key",
            "document_id", "attempts"?: {handler: int},
            "claims"?: int}
    job:   {"handler", "tenant_id", "payload": {"args", "kwargs"},
            "event_id"?, "attempts"?: int, "claims"?: int}

``claims`` counts the claims that ended without an outcome, such as with a lost
connection, before the message was sent again.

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
    Iterator,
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
    EngineTransaction,
    NoFreeConnectionError,
    cancel_requested,
    cut_after,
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
from erp_core.kernel.schema.queue import KERNEL_QUEUES
from erp_core.kernel.schema.writes import kernel_table
from erp_core.kernel.tenant_status import is_suspended
from erp_core.tables import DEAD_LETTERS
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_worker.database import (
    CONNECT_SECONDS,
    Database,
    DatabaseAwayError,
    Link,
    is_away,
    is_closed,
    open_pool,
    pauses,
    was_cut_off,
)
from erp_worker.places import Places, run_in_places
from erp_worker.stall import InHand, running
from erp_worker.unserved import report_unserved_queues

logger = logging.getLogger(__name__)

#: The queue of slow jobs, several of which run at once.
LONG_QUEUE: Final = "long"
WEBHOOKS_QUEUE: Final = "webhooks"
#: Deliveries a worker makes at once, so that a slow receiver holds up only its own company.
WEBHOOK_PLACES: Final = 3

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
#: How long each step around a handler may take, such as its commit. A
#: connection that hangs there would keep the message claimed for ever.
STEP_SECONDS: Final = 60.0
#: Work claimed this often counts a lost connection as a failed attempt:
#: perhaps the handler is what takes the database down. The next attempts then
#: count at once.
MOST_CLAIMS: Final = 10

#: Advisory lock key for scheduler leadership (``pg_try_advisory_lock``).
SCHEDULER_LOCK_KEY: Final[int] = 939472

HANDLER_DELIVERIES: Final = kernel_table("events.handler_deliveries")


class RunnerSettings(BaseSettings):
    """Worker runtime settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix="WORKER_")

    database_url: SecretStr = Field(
        default=SecretStr(DEFAULT_DATABASE_URL), validation_alias="DATABASE_URL"
    )
    #: By default all that shipped jobs use, or their work would wait for ever (issue #597).
    queues: tuple[str, ...] = Field(default=KERNEL_QUEUES)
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


class _Loss:
    """Tells whether an attempt failed because the database went away under it."""

    def __init__(self, *, is_detached: bool = False, counts: bool = False) -> None:
        self._counts = counts
        #: A detached job talks to other servers, and converts these errors itself.
        self._is_detached = is_detached
        self._error: BaseException | None = None
        self._was_closed = False

    @contextlib.contextmanager
    def watching(self, connection: asyncpg.Connection) -> Iterator[None]:
        """Look at the errors of the handler itself, which works on ``connection``."""
        try:
            yield
        except BaseException as exc:
            self._error = exc
            self._was_closed = is_closed(connection)
            raise

    def pass_on(self, exc: BaseException, name: str) -> None:
        """Raise :class:`DatabaseAwayError` if that ended the attempt and does not count."""
        if not self._counts and self._explains(exc):
            # The error itself: it may be the job's own, such as a write in a
            # transaction that the job made read-only.
            known = isinstance(exc, DatabaseAwayError) and exc.__cause__
            raise DatabaseAwayError(
                f"{name} was cut short by the database ({error_text(known or exc)})"
            ) from exc

    def _explains(self, exc: BaseException) -> bool:
        """Whether ``exc`` comes from a lost connection, and not from the handler."""
        if isinstance(exc, (HandlerTimeoutError, NoFreeConnectionError)):
            return False  # there the worker closed the connection, or had none
        if self._is_detached:
            return was_cut_off(exc)
        if exc is self._error:
            return self._was_closed or was_cut_off(exc)
        return is_away(exc)  # while connecting or committing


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
        loss = _Loss()
        try:
            async with engine_transaction_for_job(
                tenant_id=self.tenant_id,
                pool=self.engine_pool,
                acquire_timeout=ACQUIRE_SECONDS,
                step_timeout=STEP_SECONDS,
            ) as tx:
                await self._refuse_if_abandoned()  # while it waited for the connection
                connection = tx.connection
                self._open.add(connection)
                with loss.watching(tx.connection.unscoped):
                    yield HandlerContext(
                        tenant_id=self.tenant_id, event_id=self.event_id, connection=tx.connection
                    )
        except Exception as exc:
            if not self._abandoned:  # else the worker took the connection
                loss.pass_on(exc, "the job")
            raise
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
    while_suspended: bool = False,
) -> int:
    """Enqueue a ``@job`` call on ``queue`` with the tenant context serialized.

    Usable from engine code (requests, hooks, other jobs) on any
    connection: the runner restores the tenant from the message body.
    ``event_id`` makes the enqueue idempotent when the caller has a
    natural key for it (the scheduler always sets one). ``while_suspended``
    runs it although the tenant is suspended.
    """
    body: dict[str, Any] = {
        "handler": handler,
        "tenant_id": str(tenant_id),
        "payload": dict(payload) if payload else {},
        "attempts": 0,
    }
    if event_id is not None:
        body["event_id"] = str(event_id)
    if while_suspended:
        body[job_queue.WHILE_SUSPENDED] = True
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
    count_losses: bool = False,
) -> HandlerOutcome:
    """Run one ``@on_event`` handler in the event's tenant context.

    The delivery row and the side effects commit atomically; a redelivery
    then finds the row and skips. Concurrent execution finds an unfinished
    row and skips (the in-flight attempt owns the outcome). When the database
    goes away this raises :class:`DatabaseAwayError`, unless ``count_losses``
    makes that a failed attempt.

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
    loss = _Loss(counts=count_losses)
    try:
        async with engine_transaction_for_job(
            tenant_id=event.tenant_id,
            pool=engine_pool,
            acquire_timeout=ACQUIRE_SECONDS,
            step_timeout=STEP_SECONDS,
        ) as tx:
            with loss.watching(tx.connection.unscoped):
                # Another worker that runs the same event is waited for.
                with cut_after(tx.connection.unscoped, timeout_seconds + STEP_SECONDS):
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
                await _finish_delivery(tx, handler_name, event.event_id)
                if from_outbox:
                    await _undo_after_erasure(tx.connection, event, before=erasures)
    except NoFreeConnectionError:
        raise  # the handler never started: the caller gives the message back
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, asyncio.CancelledError) and cancel_requested():
            raise
        loss.pass_on(exc, name)
        return _failed_attempt(name, exc, policy, event.attempts + 1, erasures_before=erasures)
    return HandlerOutcome(disposition="ok")


async def _finish_delivery(tx: EngineTransaction, handler_name: str, event_id: UUID) -> None:
    with cut_after(tx.connection.unscoped, STEP_SECONDS):
        await update(
            tx.connection, HANDLER_DELIVERIES, (handler_name, event_id), {"finished_at": NOW}
        )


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
        except (NoFreeConnectionError, DatabaseAwayError) as exc:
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
    count_losses: bool = False,
) -> HandlerOutcome:
    """Run one ``@job`` function in the message's tenant context.

    With an ``event_id`` the run is claimed exactly like an event handler;
    without one there is no dedupe row, so the function must be idempotent
    on business keys. ``transaction=False`` runs it on a
    :class:`DetachedContext`: a finished delivery is still skipped, but
    nothing marks a running one, so such a job is idempotent as well. For
    ``count_losses`` see :func:`run_event_handler`.
    """
    args = payload.get("args", [])
    kwargs = payload.get("kwargs", {})

    name = f"job {handler_name} for tenant {tenant_id}"

    erasures: int | None = None

    async def _in_transaction(tx: EngineTransaction) -> HandlerOutcome:
        nonlocal erasures
        erasures = await erasures_so_far(tx.connection, tenant_id=tenant_id)
        if event_id is not None:
            with cut_after(tx.connection.unscoped, timeout_seconds + STEP_SECONDS):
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
            await _finish_delivery(tx, handler_name, event_id)
        return HandlerOutcome(disposition="ok")

    tx: EngineTransaction | None = None
    started = False
    loss = _Loss(is_detached=not transaction, counts=count_losses)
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
            tenant_id=tenant_id,
            pool=engine_pool,
            acquire_timeout=ACQUIRE_SECONDS,
            step_timeout=STEP_SECONDS,
        ) as tx:
            started = True
            with loss.watching(tx.connection.unscoped):
                outcome = await _in_transaction(tx)
    except (Exception, asyncio.CancelledError) as exc:
        if _is_no_attempt(exc, started=started):
            if tx is not None and tx.committed:
                # Shutdown came during the commit, which went through: the
                # caller archives the message, or the job would run again.
                return HandlerOutcome(disposition="ok")
            raise
        loss.pass_on(exc, name)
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

    async def once[T](self, step: Callable[[asyncpg.Connection], Awaitable[T]]) -> T:
        """Run ``step`` within the time limit."""
        with cut_after(self.current, self._step_seconds):
            return await step(self.current)

    async def run[T](self, step: Callable[[asyncpg.Connection], Awaitable[T]]) -> T:
        """Run ``step``, and once more on a fresh connection when this one broke.

        The first try may have gone through all the same, so ``step`` must be
        safe to repeat.
        """
        try:
            return await self.once(step)
        except Exception as exc:
            if self._pool is None or not self.is_closed():
                raise
            logger.warning("lost a queue connection (%s); opening another", error_text(exc))
        self.current = await self._pool.acquire(timeout=self._step_seconds)
        return await self.once(step)

    @property
    def can_be_replaced(self) -> bool:
        """Whether another connection can take its place."""
        return self._pool is not None

    def is_closed(self) -> bool:
        """Whether the connection broke and no other could be opened yet."""
        return is_closed(self.current)


@contextlib.asynccontextmanager
async def _queue_connection(
    pool: asyncpg.Pool, *, lease_seconds: int
) -> AsyncIterator[QueueConnection]:
    """One connection of ``pool`` for a batch, or the ones that replaced it."""
    # A renewal starts a third into the lease. A dead connection, a new one and
    # the second try then still fit into the rest.
    step_seconds = lease_seconds / 5
    connection = QueueConnection(
        await pool.acquire(timeout=step_seconds), pool=pool, step_seconds=step_seconds
    )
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
        is_told = False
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
                is_told = False
            except Exception as exc:
                if not is_told:
                    logger.warning(
                        "could not renew the lease of message %d on %s (%s); trying again",
                        self.message.msg_id,
                        self.queue,
                        error_text(exc),
                    )
                is_told = True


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

    While the database is away this tries again until it is back: giving up would
    run a handler again whose work is saved.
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

    await _insist(connection, settle, f"the outcome of message {queue_msg_id} on {queue}")


async def _insist(
    connection: QueueConnection, step: Callable[[asyncpg.Connection], Awaitable[None]], what: str
) -> None:
    """Run ``step``, which writes ``what``, until the database takes it."""
    is_told = False
    for pause in pauses():
        try:
            await connection.run(step)
        except Exception as exc:
            if not (connection.can_be_replaced and (connection.is_closed() or is_away(exc))):
                raise
            if not is_told:
                logger.warning("could not write %s (%s); trying again", what, error_text(exc))
            is_told = True
            await asyncio.sleep(pause)
        else:
            return


class _EventResults:
    """How the handlers of one event message ended so far."""

    def __init__(self, event: WorkerEvent, body: Mapping[str, Any], claims: int) -> None:
        self.dead_letters: list[_DeadLetter] = []
        self._event = event
        self._body = body
        self._claims = claims
        self._attempts: dict[str, int] = dict(body.get("attempts", {}))
        self._failed: list[str] = []
        self._delays: list[float] = []

    def attempts_of(self, handler_name: str) -> int:
        return self._attempts.get(handler_name, 0)

    def add(self, handler_name: str, outcome: HandlerOutcome) -> None:
        """Count how a handler ended."""
        if outcome.disposition in ("retry", "later"):
            self._delays.append(outcome.delay_seconds)
        if outcome.disposition in ("retry", "dead"):
            self._failed.append(handler_name)
        if outcome.disposition == "dead":
            self.dead_letters.append(
                _DeadLetter(
                    handler=handler_name,
                    tenant_id=self._event.tenant_id,
                    event_id=self._event.event_id,
                    attempts=self.attempts_of(handler_name) + 1,
                    last_error=outcome.last_error,
                    erasures_before=outcome.erasures_before,
                )
            )

    def is_empty(self) -> bool:
        """Whether there is nothing to write: no failure, and nobody who comes back."""
        return not (self._failed or self._delays)

    async def settle(
        self,
        connection: QueueConnection,
        *,
        queue: str,
        queue_msg_id: int,
        lease: Lease | None,
        unfinished: bool = False,
    ) -> None:
        """Write the outcome; an ``unfinished`` message comes back for the other handlers."""
        retry_body: dict[str, Any] | None = None
        if self._delays or unfinished:
            # Handlers that finished will claim-skip on redelivery.
            counted = {name: self.attempts_of(name) + 1 for name in self._failed}
            retry_body = _sent_again(self._body, self._claims, {**self._attempts, **counted})
        await _settle(
            connection,
            queue=queue,
            queue_msg_id=queue_msg_id,
            body=self._body,
            lease=lease,
            dead_letters=self.dead_letters,
            retry_body=retry_body,
            retry_delay=max(self._delays, default=0.0),
        )


def _claims(body: Mapping[str, Any], lease: Lease | None) -> int:
    """How many claims of this work had no outcome so far, with the present one."""
    return int(body.get("claims", 0)) + (lease.message.read_ct if lease is not None else 1)


def _sent_again(body: Mapping[str, Any], claims: int, attempts: Any) -> dict[str, Any]:
    """The message for the next attempt, now that the present claim has its outcome.

    The new message starts at no claims, so it takes the old ones with it.
    """
    earlier = {"claims": claims - 1} if claims > 1 else {}
    return {**body, "attempts": attempts, **earlier}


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
    entries = handlers.handlers_for(event.event_type)
    if not entries:
        logger.info("no handlers for %s; archiving", event.event_type)
        await _archive(worker_connection, queue, queue_msg_id)
        return
    claims = _claims(body, lease)
    results = _EventResults(event, body, claims)
    unfinished = False

    def in_hand(handler_name: str, policy: RetryPolicy, attempts: int) -> InHand:
        async def fail(connection: asyncpg.Connection, why: str) -> None:
            results.add(handler_name, _retry_or_dead(policy, attempts + 1, why))
            # Counted whoever has the message by now: it stops them as well.
            await results.settle(
                QueueConnection(connection),
                queue=queue,
                queue_msg_id=queue_msg_id,
                lease=None,
                unfinished=True,
            )

        return InHand(f"handler {handler_name}", fail)

    async with lease.held() if lease is not None else contextlib.nullcontext():
        for spec, fn in entries:
            handler_name = f"{fn.__module__}.{fn.__qualname__}"
            event_attempts = results.attempts_of(handler_name)
            if event_attempts >= spec.max_attempts:
                continue  # dead-lettered; the message is back for another handler
            policy = RetryPolicy(
                max_attempts=spec.max_attempts,
                base_delay_seconds=spec.base_delay_seconds,
                max_delay_seconds=spec.max_delay_seconds,
                backoff=spec.backoff,
            )
            try:
                with running(in_hand(handler_name, policy, event_attempts)):
                    outcome = await run_event_handler(
                        engine_pool,
                        handler_name=handler_name,
                        fn=fn,
                        event=replace(event, attempts=event_attempts),
                        policy=policy,
                        timeout_seconds=spec.timeout_seconds,
                        from_outbox=True,
                        count_losses=claims >= MOST_CLAIMS,
                    )
            except (NoFreeConnectionError, DatabaseAwayError) as exc:
                if results.is_empty():
                    raise  # nothing to count: the message goes back as it is
                logger.warning(
                    "handler %s for event %s runs again later: %s",
                    handler_name,
                    event.event_id,
                    exc,
                )
                unfinished = True
                break
            results.add(handler_name, outcome)
    await results.settle(
        worker_connection,
        queue=queue,
        queue_msg_id=queue_msg_id,
        lease=lease,
        unfinished=unfinished,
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
    claims = _claims(body, lease)
    tenant_id = UUID(str(body["tenant_id"]))
    raw_event_id = body.get("event_id")
    event_id = UUID(str(raw_event_id)) if raw_event_id is not None else None

    async def settle(
        connection: QueueConnection, outcome: HandlerOutcome, lease: Lease | None
    ) -> None:
        new_body: dict[str, Any] | None = None
        dead_letters: list[_DeadLetter] = []
        if outcome.disposition == "retry":
            new_body = _sent_again(body, claims, attempts_made + 1)
        elif outcome.disposition == "later":
            new_body = _sent_again(body, claims, attempts_made)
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
            connection,
            queue=queue,
            queue_msg_id=queue_msg_id,
            body=body,
            lease=lease,
            dead_letters=dead_letters,
            retry_body=new_body,
            retry_delay=outcome.delay_seconds,
        )

    async def fail(connection: asyncpg.Connection, why: str) -> None:
        outcome = _retry_or_dead(spec.retry_policy, attempts_made + 1, why)
        # Counted whoever has the message by now: it stops them as well.
        await settle(QueueConnection(connection), outcome, None)

    async with lease.held() if lease is not None else contextlib.nullcontext():
        with running(InHand(f"job {handler_name} for tenant {tenant_id}", fail)):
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
                count_losses=claims >= MOST_CLAIMS,
            )
    await settle(worker_connection, outcome, lease)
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
    link: Link | None = None,
) -> None:
    """Read ``queue`` until ``stop_event`` is set, executing every message.

    Once it is set, the message in hand finishes and no other is started: the
    rest of a claimed batch is released back to the queue. While the database is
    away it waits; ``link`` tells the rest of the worker.
    """
    del schedules  # jobs and schedules share the job registry; nothing queue-specific.
    link = link or Database().link(f"queue {queue}", stop_event)
    while not stop_event.is_set():
        claimed = 0
        try:
            async with link.trying():
                await _handlers_can_work(engine_pool, link)
                async with _queue_connection(
                    worker_pool, lease_seconds=visibility_timeout_seconds
                ) as connection:
                    rows = await connection.once(
                        lambda current: job_queue.read(
                            current, queue, vt=visibility_timeout_seconds, qty=batch_size
                        )
                    )
                    link.reached()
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
        if not claimed and not link.is_lost:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=1.0)


async def _handlers_can_work(engine_pool: asyncpg.Pool, link: Link) -> None:
    """After an outage: claim nothing before the handlers get a connection as well."""
    if link.is_lost:
        async with engine_pool.acquire(timeout=CONNECT_SECONDS) as connection:
            with cut_after(connection, CONNECT_SECONDS):
                await connection.fetchval("SELECT 1")


async def consume_in_places(
    worker_pool: asyncpg.Pool,
    engine_pool: asyncpg.Pool,
    *,
    queue: str,
    jobs: JobRegistry,
    number: int,
    visibility_timeout_seconds: int = VISIBILITY_TIMEOUT_SECONDS,
    stop_event: asyncio.Event,
    link: Link | None = None,
) -> None:
    """Consume ``queue`` like :func:`consume_queue`, several jobs at once (:mod:`.places`)."""
    link = link or Database().link(f"queue {queue}", stop_event)
    places = Places(jobs, queue, number)

    async def claim(skip: Collection[str]) -> job_queue.QueueMessage | None:
        await link.wait()
        if stop_event.is_set():
            return None
        async with link.trying():
            await _handlers_can_work(engine_pool, link)
            async with _queue_connection(
                worker_pool, lease_seconds=visibility_timeout_seconds
            ) as connection:
                return await connection.once(
                    lambda current: job_queue.claim_in_turn(
                        current, queue, vt=visibility_timeout_seconds, skip=skip, kinds=places.kinds
                    )
                )
        return None

    async def run(message: job_queue.QueueMessage) -> None:
        try:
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
        except Exception as exc:
            if not is_away(exc):
                raise
            link.lost(exc)

    await run_in_places(places, claim=claim, run=run, stop_event=stop_event)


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
                # The first was read just now, without those of suspended tenants.
                if index > 0 and await _must_wait(connection, body):
                    logger.info(
                        "message %d on %s waits: its tenant is suspended", row.msg_id, queue
                    )
                    await _release(connection, queue, [row])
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
            except DatabaseAwayError as exc:
                logger.warning(
                    "message %d on %s runs again, and this was no attempt: %s",
                    row.msg_id,
                    queue,
                    exc,
                )
                await _release(connection, queue, [row])
                raise
            except Exception as exc:
                if connection.is_closed() or was_cut_off(exc):
                    raise DatabaseAwayError(f"lost the connection to queue {queue}") from exc
                # Never let one poison message kill the consumer; the
                # message is delivered again when its lease runs out.
                logger.exception("runner bug on %s", queue)
    finally:
        # Also when the message in hand was cancelled at the end of the grace period.
        await _release(connection, queue, rows[started:])


async def _must_wait(connection: QueueConnection, body: object) -> bool:
    """Whether the tenant was suspended after the message was claimed.

    The read leaves the messages of suspended tenants alone, but the ones before
    this in the batch may have taken long.
    """
    if not isinstance(body, Mapping) or body.get(job_queue.WHILE_SUSPENDED) is True:
        return False
    try:
        tenant_id = UUID(str(body.get("tenant_id")))
    except ValueError:
        return False  # malformed: process_message archives it
    return await connection.run(lambda current: is_suspended(current, tenant_id))


async def _release(
    connection: QueueConnection, queue: str, rows: Sequence[job_queue.QueueMessage]
) -> None:
    """Hand claimed, unstarted messages back; on failure their lease runs out instead."""
    if not rows:
        return
    try:
        released = await connection.run(lambda current: job_queue.release(current, queue, rows))
    except Exception as exc:
        logger.warning(
            "could not release %d message(s) on %s: %s", len(rows), queue, error_text(exc)
        )
    else:
        logger.info("released %d unstarted message(s) on %s", released, queue)


async def run_forever_runner(
    settings: RunnerSettings | None = None,
    *,
    handlers: EventHandlerRegistry | None = None,
    jobs: JobRegistry | None = None,
    stop_event: asyncio.Event,
    watch: Callable[[asyncio.Task[None]], None],
    database: Database | None = None,
) -> None:
    """Consume every queue with its own pool until ``stop_event`` is set.

    Separate pools per queue (``ARCHITECTURE.md`` §13.3): a slow ``long``
    job cannot starve ``events``. Handler transactions share one engine
    pool regardless of queue, with at least one connection for each queue and
    one more for each place of ``long`` and ``webhooks``, the only ones that run
    several jobs at once. ``watch``
    sees every consumer task, so a crash is reported even while another
    consumer's handler keeps the group open.
    """
    from erp_core.events import get_event_handlers
    from erp_core.jobs import get_jobs

    resolved = settings or RunnerSettings()
    resolved_handlers = handlers if handlers is not None else get_event_handlers()
    resolved_jobs = jobs if jobs is not None else get_jobs()
    dsn = resolved.database_url.get_secret_value()
    database = database or Database()
    places = {
        queue: number
        for queue, number in ((LONG_QUEUE, child_places()), (WEBHOOKS_QUEUE, WEBHOOK_PLACES))
        if queue in resolved.queues
    }
    engine_connections = max(resolved.pool_max_size, len(resolved.queues)) + sum(places.values())

    def pool_size(queue: str) -> int:
        # In places each job holds one, and so does looking for the next.
        return resolved.pool_max_size + places.get(queue, 0)

    try:
        async with contextlib.AsyncExitStack() as pools:
            # Handler transactions get their own pool, so a busy queue's consumers
            # never starve the jobs of a connection (one role, two pools).
            engine_pool = await pools.enter_async_context(
                open_pool(dsn, max_size=engine_connections)
            )
            await _load_catalog_hooks(engine_pool, database.link("job runner", stop_event))
            queue_pools = {
                queue: await pools.enter_async_context(open_pool(dsn, max_size=pool_size(queue)))
                for queue in resolved.queues
            }
            logger.info("job runner started", extra={"queues": resolved.queues})
            async with asyncio.TaskGroup() as group:
                for queue, pool in queue_pools.items():
                    link = database.link(f"queue {queue}", stop_event)
                    if queue in places:
                        consume = consume_in_places(
                            pool,
                            engine_pool,
                            queue=queue,
                            jobs=resolved_jobs,
                            number=places[queue],
                            visibility_timeout_seconds=resolved.visibility_timeout_seconds,
                            stop_event=stop_event,
                            link=link,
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
                            link=link,
                        )
                    consumer = group.create_task(consume, name=f"consumer-{queue}")
                    watch(consumer)
                group.create_task(
                    report_unserved_queues(
                        engine_pool, served=resolved.queues, stop_event=stop_event
                    ),
                    name="unserved-queues",
                )
    finally:
        logger.info("job runner stopped")


async def _load_catalog_hooks(engine_pool: asyncpg.Pool, link: Link) -> None:
    """The kernel hooks that follow the catalog (document rules, #358), before the first job.

    Job transactions check them again.
    """
    while not (link.is_reached or link.stops):
        async with link.trying(), engine_pool.acquire(timeout=CONNECT_SECONDS) as connection:
            with cut_after(connection, STEP_SECONDS):
                await ensure_catalog_hooks(connection)


def scheduled_tick_id(schedule: str, tenant_id: UUID, fire_time: datetime) -> UUID:
    """Deterministic ``event_id`` for one schedule tick: exactly-once per tick."""
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"erp:schedule:{schedule}:{tenant_id}:{fire_time.isoformat()}"
    )


def utcnow() -> datetime:
    """Timezone-aware now for schedule math."""
    return datetime.now(UTC)
