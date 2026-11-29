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
  (:func:`require_rate_limit`, per principal and per tenant), and open
  streams count against the concurrent-stream caps
  (``RATE_LIMIT_STREAMS_PER_USER`` / ``RATE_LIMIT_STREAMS_PER_TENANT``):
  past either cap the subscribe fails with ``429`` problem+json.
* The stream closes when the caller's token expires (``exp``), so a
  revoked user stops receiving hints; the client reconnects with a fresh
  token. After any reconnect that follows a successful connection the
  client re-invalidates the subscribed entities (hints may have been lost
  while either listener reconnected).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Final
from uuid import UUID

from erp_core.db import EngineSettings, EngineTransaction, engine_transaction_for
from erp_core.deps import CurrentContext
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.realtime import REALTIME_CHANNEL, supervise_channel_listener
from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRouter

from erp_api.ratelimit import rate_limit_headers, require_rate_limit
from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.common import _check_entity_key
from erp_api.resource.compiled import EngineHandle, _ensure_any_grant

logger = logging.getLogger(__name__)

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
    Open streams also hold a slot per principal and per tenant
    (:meth:`try_acquire_slot` / :meth:`release_slot`); past either cap the
    subscribe is refused with 429.
    """

    _subscribers: set[_Subscriber] = field(default_factory=set, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _listener_task: asyncio.Task[None] | None = field(default=None, init=False)
    _stopping: bool = field(default=False, init=False)
    _user_streams: dict[str, int] = field(default_factory=dict, init=False)
    _tenant_streams: dict[str, int] = field(default_factory=dict, init=False)

    async def subscribe(
        self, *, tenant_id: str, entities: frozenset[str]
    ) -> tuple[asyncio.Queue[dict[str, Any]], Callable[[], Awaitable[None]]]:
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

    async def try_acquire_slot(
        self, *, principal_key: str, tenant_key: str, per_user: int, per_tenant: int
    ) -> bool:
        """Take one concurrent-stream slot per principal and per tenant."""
        async with self._lock:
            if self._user_streams.get(principal_key, 0) >= per_user:
                return False
            if self._tenant_streams.get(tenant_key, 0) >= per_tenant:
                return False
            self._user_streams[principal_key] = self._user_streams.get(principal_key, 0) + 1
            self._tenant_streams[tenant_key] = self._tenant_streams.get(tenant_key, 0) + 1
            return True

    async def release_slot(self, *, principal_key: str, tenant_key: str) -> None:
        """Return a slot taken by :meth:`try_acquire_slot`."""
        async with self._lock:
            remaining_user = self._user_streams.get(principal_key, 0) - 1
            if remaining_user <= 0:
                self._user_streams.pop(principal_key, None)
            else:
                self._user_streams[principal_key] = remaining_user
            remaining_tenant = self._tenant_streams.get(tenant_key, 0) - 1
            if remaining_tenant <= 0:
                self._tenant_streams.pop(tenant_key, None)
            else:
                self._tenant_streams[tenant_key] = remaining_tenant

    def publish_local(self, hint: dict[str, Any]) -> None:
        """Fan one hint out without a database (tests and offline use)."""
        tenant_id = hint.get("tenant_id")
        entity = hint.get("entity")
        if not isinstance(tenant_id, str) or not isinstance(entity, str):
            return
        client_hint = {
            "entity": entity,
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
        """Drop every subscriber and slot (tests)."""
        async with self._lock:
            self._subscribers.clear()
            self._user_streams.clear()
            self._tenant_streams.clear()

    async def start(self) -> None:
        """Begin the shared listener; the lifespan calls this at startup."""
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
        url = EngineSettings().database_url.get_secret_value()
        await supervise_channel_listener(
            url,
            REALTIME_CHANNEL,
            self._on_notify,
            application_name="justerp-realtime-listener",
            on_connected=lambda: logger.info("listening for %s", REALTIME_CHANNEL),
            is_stopping=lambda: self._stopping,
        )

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
        await get_compiled_entity(tx, tenant_id=engine.tenant_id, entity_key=entity_key)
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


def _stream_expires_at(request: Request) -> float | None:
    """Unverified ``exp`` of the subscribe-time bearer token, if parseable.

    The token was verified when the context was built; ``exp`` only
    schedules the stream's end so a revoked user stops receiving hints and
    the client reconnects (where the token is verified again). A missing
    or unparseable ``exp`` leaves the stream open (heartbeats only).
    """
    authorization = request.headers.get("authorization")
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    try:
        _header, payload, _signature = token.split(".")
        padded = payload + "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, binascii.Error):
        return None
    if not isinstance(claims, dict):
        return None
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    return float(exp)


def _stream_limit_exceeded(limit: int) -> HTTPException:
    """429 for a tripped concurrent-stream cap (same shape as rate limits)."""
    wait = 1
    return HTTPException(
        status_code=429,
        detail="Too many realtime streams open, retry shortly",
        headers={
            "Retry-After": str(wait),
            **rate_limit_headers(limit=limit, remaining=0, reset=wait),
        },
    )


async def _subscribe_stream(
    request: Request,
    ctx: CurrentContext,
    registries: EngineRegistries,
    entities: list[str],
) -> StreamingResponse:
    deduped = list(dict.fromkeys(entities))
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

    settings = request.app.state.rate_limit_settings
    principal_key = f"{ctx.tenant_id}:{ctx.principal_type}:{ctx.user_id}"
    tenant_key = ctx.tenant_id
    slots = await hub.try_acquire_slot(
        principal_key=principal_key,
        tenant_key=tenant_key,
        per_user=settings.rate_limit_streams_per_user,
        per_tenant=settings.rate_limit_streams_per_tenant,
    )
    if not slots:
        # Report the cap that tripped, per-user first like require_rate_limit.
        async with hub._lock:
            user_count = hub._user_streams.get(principal_key, 0)
        if user_count >= settings.rate_limit_streams_per_user:
            raise _stream_limit_exceeded(settings.rate_limit_streams_per_user)
        raise _stream_limit_exceeded(settings.rate_limit_streams_per_tenant)

    wanted = frozenset(deduped)
    queue, unsubscribe = await hub.subscribe(tenant_id=ctx.tenant_id, entities=wanted)
    expires_at = _stream_expires_at(request)

    async def _events() -> AsyncIterator[str]:
        try:
            yield ": connected\n\n"
            # Poll for disconnects every second: a bare
            # ``wait_for(queue.get(), HEARTBEAT_INTERVAL_SECONDS)`` would
            # otherwise hold a dead stream open for up to 15s after the
            # client goes away, leaking its subscriber and slot.
            last_beat = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                timeout = 1.0
                if expires_at is not None:
                    remaining = expires_at - time.time()
                    if remaining <= 0:
                        break
                    timeout = min(timeout, remaining)
                try:
                    hint = await asyncio.wait_for(queue.get(), timeout=timeout)
                except TimeoutError:
                    if await request.is_disconnected():
                        break
                    if expires_at is not None and time.time() >= expires_at:
                        break
                    if time.monotonic() - last_beat >= HEARTBEAT_INTERVAL_SECONDS:
                        last_beat = time.monotonic()
                        yield ": heartbeat\n\n"
                    continue
                yield f"data: {json.dumps(hint)}\n\n"
        finally:
            await unsubscribe()
            await hub.release_slot(principal_key=principal_key, tenant_key=tenant_key)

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
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "SSE hint stream",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        401: {"description": "Missing or invalid bearer token"},
        403: {"description": "No read permission on a requested entity"},
        404: {"description": "Unknown entity"},
        429: {"description": "Rate limit or concurrent-stream cap exceeded"},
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
    streams, and the stream ends when the token expires.
    """
    return await _subscribe_stream(request, ctx, registries, list(entity))
