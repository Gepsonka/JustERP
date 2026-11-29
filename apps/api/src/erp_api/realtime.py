"""Server-sent events stream for live invalidation hints (``ARCHITECTURE.md`` §17.3).

Replaces Supabase Realtime Broadcast: the worker dispatcher notifies the
``realtime_hints`` channel per entity event (``apps/worker``), and this
module fans hints out to SSE subscribers in memory. Hints are
``{entity, id, version, event}`` with no field values; clients refetch
through the API so role, field-level, record-rule and tenant filtering
all still apply.

* Auth comes from the normal bearer token in the ``Authorization`` header
  (never a token in the URL), verified by :func:`get_request_context`.
* On subscribe every requested entity is checked for ``read`` exactly like
  the resource API (``403`` problem+json otherwise, ``404`` for unknown
  entities). Only hints whose ``tenant_id`` equals the caller's tenant are
  ever sent.
* Each API replica holds **one** ``LISTEN realtime_hints`` connection no
  matter how many clients subscribe; hints fan out in memory.
* Connection attempts run through the existing rate-limit buckets
  (:func:`require_rate_limit`, per principal and per tenant), so floods of
  stream opens trip the same ``429`` as any other endpoint.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.db import EngineSettings, EngineTransaction, engine_transaction_for
from erp_core.deps import CurrentContext
from erp_core.metadata.compiler import get_compiled_entity
from fastapi import Depends, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRouter

from erp_api.ratelimit import require_rate_limit
from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.common import _check_entity_key
from erp_api.resource.compiled import EngineHandle, _ensure_any_grant

logger = logging.getLogger(__name__)

#: Postgres channel the worker notifies per entity event.
REALTIME_CHANNEL: Final[str] = "realtime_hints"

#: Heartbeat comment interval so proxies keep the stream open.
HEARTBEAT_INTERVAL_SECONDS: Final[float] = 15.0

#: Per-subscriber queue depth; slow readers drop hints (they refetch on
#: the next hint they do receive, so a drop only delays a refresh).
SUBSCRIBER_QUEUE_SIZE: Final[int] = 100

router = APIRouter(
    prefix="/api/v1/realtime",
    tags=["realtime"],
    dependencies=[Depends(require_rate_limit)],
)

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


@dataclass(frozen=True, slots=True)
class _Subscriber:
    """One open SSE stream: tenant scope plus the entities on screen."""

    tenant_id: str
    entities: frozenset[str]
    queue: asyncio.Queue[dict[str, Any]]


@dataclass(slots=True)
class RealtimeHub:
    """In-memory fan-out over a single ``LISTEN`` connection per replica.

    Subscribers register with their tenant and entities; the one listener
    connection parses every ``realtime_hints`` notify and queues a client
    hint (``{entity, id, version, event}``, no tenant) to each matching
    subscriber. ``publish_local`` injects hints without a database (tests).
    """

    _subscribers: set[_Subscriber] = field(default_factory=set, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _listener_task: asyncio.Task[None] | None = field(default=None, init=False)
    _stopping: bool = field(default=False, init=False)

    async def subscribe(
        self, *, tenant_id: str, entities: frozenset[str]
    ) -> tuple[asyncio.Queue[dict[str, Any]], Any]:
        """Register one stream; returns its queue and an unsubscribe callable."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE)
        subscriber = _Subscriber(tenant_id=tenant_id, entities=entities, queue=queue)
        async with self._lock:
            self._subscribers.add(subscriber)
        await self._ensure_listener()

        async def _unsubscribe() -> None:
            async with self._lock:
                self._subscribers.discard(subscriber)

        return queue, _unsubscribe

    def publish_local(self, hint: dict[str, Any]) -> None:
        """Fan one hint out without a database (tests and offline use)."""
        tenant_id = hint.get("tenant_id")
        entity = hint.get("entity")
        if not isinstance(tenant_id, str) or not isinstance(entity, str):
            return
        client_hint = {
            "entity": hint.get("entity"),
            "id": hint.get("id"),
            "version": hint.get("version"),
            "event": hint.get("event"),
        }
        for subscriber in list(self._subscribers):
            if subscriber.tenant_id != tenant_id or entity not in subscriber.entities:
                continue
            try:
                subscriber.queue.put_nowait(client_hint)
            except asyncio.QueueFull:
                continue

    async def reset_for_tests(self) -> None:
        """Drop every subscriber (tests); the listener task is left running."""
        async with self._lock:
            self._subscribers.clear()

    async def start(self) -> None:
        """Begin the shared listener (best-effort; lifespan calls this)."""
        await self._ensure_listener()

    async def stop(self) -> None:
        """Cancel the shared listener (lifespan shutdown)."""
        self._stopping = True
        task = self._listener_task
        self._listener_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._stopping = False

    async def _ensure_listener(self) -> None:
        task = self._listener_task
        if task is not None and not task.done():
            return
        self._listener_task = asyncio.create_task(self._supervise(), name="realtime-hints-listener")

    async def _supervise(self) -> None:
        backoff = 0.5
        while not self._stopping:
            try:
                url = EngineSettings().database_url.get_secret_value()
                connection = await asyncpg.connect(
                    url,
                    timeout=5,
                    server_settings={"application_name": "justerp-realtime-listener"},
                )
            except Exception:
                logger.warning(
                    "realtime_hints listener: connect failed; retrying",
                    exc_info=True,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            backoff = 0.5
            try:
                await connection.add_listener(REALTIME_CHANNEL, self._on_notify)
                logger.info("listening for %s", REALTIME_CHANNEL)
                loop = asyncio.get_running_loop()
                terminated = loop.create_future()

                def _on_terminate(
                    _conn: object,
                    _terminated: asyncio.Future[bool] = terminated,
                    _loop: asyncio.AbstractEventLoop = loop,
                ) -> None:
                    if not _terminated.done():
                        _loop.call_soon_threadsafe(_terminated.set_result, True)

                connection.add_termination_listener(_on_terminate)
                await terminated
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await connection.close()
                raise
            except Exception:
                logger.warning(
                    "realtime_hints listener: error; reconnecting",
                    exc_info=True,
                )
                with contextlib.suppress(Exception):
                    await connection.close()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            else:
                with contextlib.suppress(Exception):
                    await connection.close()

    def _on_notify(
        self,
        _connection: object,
        _pid: int,
        _channel: str,
        payload: str,
    ) -> None:
        try:
            raw: Any = json.loads(payload)
        except ValueError:
            return
        if not isinstance(raw, dict):
            return
        tenant_id = raw.get("tenant_id")
        entity = raw.get("entity")
        hint_id = raw.get("id")
        version = raw.get("version")
        event = raw.get("event")
        if (
            not isinstance(tenant_id, str)
            or not isinstance(entity, str)
            or not isinstance(hint_id, str)
            or isinstance(version, bool)
            or not isinstance(version, int)
            or not isinstance(event, str)
        ):
            return
        self.publish_local(
            {
                "tenant_id": tenant_id,
                "entity": entity,
                "id": hint_id,
                "version": version,
                "event": event,
            }
        )


#: Process-wide fan-out: one ``LISTEN`` per replica, shared by every stream.
hub = RealtimeHub()


async def _check_subscribe_permissions(
    tx: EngineTransaction,
    registries: EngineRegistries,
    ctx: CurrentContext,
    entities: list[str],
) -> None:
    """Refuse unknown entities (404) and unreadable ones (403, like resource)."""
    engine = EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )
    for entity_key in entities:
        _check_entity_key(entity_key)
        try:
            await get_compiled_entity(tx, tenant_id=engine.tenant_id, entity_key=entity_key)
        except errors.NotFound:
            raise
        bundle = await engine.permissions.for_entity(
            tx.connection, tenant_id=engine.tenant_id, entity_key=entity_key
        )
        await _ensure_any_grant(
            bundle,
            engine=engine,
            entity_key=entity_key,
            right="read",
            document_id=None,
        )


async def _subscribe_stream(
    request: Request,
    ctx: CurrentContext,
    registries: EngineRegistries,
    entities: list[str],
) -> StreamingResponse:
    deduped = list(dict.fromkeys(entities))
    if not deduped:
        raise errors.ValidationError(
            "At least one 'entity' query parameter is required",
            field_errors=[{"field": "entity", "message": "at least one entity is required"}],
        )
    # Short-lived permission check: reuse the resource gate so the stream
    # refuses exactly what a list would refuse (403 names only entity +
    # right). The transaction commits before streaming starts, so no pool
    # connection is held for the life of the stream.
    async with engine_transaction_for(
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        principal_type=ctx.principal_type,
    ) as tx:
        await _check_subscribe_permissions(tx, registries, ctx, deduped)

    wanted = frozenset(deduped)
    queue, unsubscribe = await hub.subscribe(tenant_id=ctx.tenant_id, entities=wanted)

    async def _events() -> AsyncIterator[str]:
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    hint = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_INTERVAL_SECONDS)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                yield f"data: {json.dumps(hint)}\n\n"
        finally:
            await unsubscribe()

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/stream",
    responses={
        400: {"description": "Missing entity parameter"},
        401: {"description": "Missing or invalid bearer token"},
        403: {"description": "No read permission on a requested entity"},
        404: {"description": "Unknown entity"},
        429: {"description": "Rate limit exceeded"},
    },
)
async def stream_realtime(
    request: Request,
    ctx: CurrentContext,
    registries: RegistriesContext,
    entity: Annotated[
        list[str],
        Query(
            description="Entity keys to subscribe to"
            " (repeat per entity, e.g."
            " ?entity=crm.Customer&entity=sales.SalesOrder)",
        ),
    ],
) -> StreamingResponse:
    """Subscribe to live invalidation hints for ``entity`` (SSE, §17.3).

    The ``Authorization: Bearer`` header carries the normal API token
    (never a token in the URL). Every ``entity`` needs ``read``: without it
    the subscribe fails with ``403`` problem+json and nothing streams.
    Hints are ``{entity, id, version, event}`` (no field values) scoped to
    the caller's tenant; heartbeat comments keep proxies from closing idle
    streams.
    """
    return await _subscribe_stream(request, ctx, registries, list(entity))
