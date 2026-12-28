"""Outbound webhook fan-out and delivery (issue #55, §13.3, §13.4).

Two registrations, both wired through ``CoreModule.register``:

- ``webhooks.fanout`` — an ``@on_event("*")`` handler. Every dispatched
  outbox event fans out to the tenant's matching active subscriptions:
  one ``webhooks.delivery_log`` row plus one ``webhooks.deliver`` job per
  subscription. Row creation is idempotent on ``(subscription, event)``
  and the job carries the stable ``delivery_id`` as its ``event_id``, so
  handler redelivery can neither duplicate rows nor duplicate jobs.
- ``webhooks.deliver`` — a ``@job`` on the ``webhooks`` queue performing
  one signed POST attempt. It owns its retry schedule (below) instead of
  the runner's: on failure it records the attempt and enqueues the next
  try with the computed delay; on success or exhaustion it goes terminal.
  The delivery row is locked per attempt, so concurrent runs serialize
  and crashes simply leave the row for the next attempt.

Retry schedule (full jitter, ceilings shown; :func:`delivery_backoff`):

- attempt 1 → 2: 30s; 2 → 3: 2m; 3 → 4: 10m; 4 → 5: 30m;
  5 → 6: 1h; 6 → 7: 2h; 7 → 8: 6h; 8 → 9: 12h.

Nine attempts total (about a day of trying), then ``dead``. Only
network errors, timeouts, ``429`` and ``5xx`` retry; other ``4xx``
responses go ``dead`` immediately (the receiver understood the request
and refused it — retrying would just repeat the refusal).
"""

from __future__ import annotations

import json
import logging
import random
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from erp_core import sdk
from erp_core.events import EventHandlerRegistry, WorkerEvent, on_event
from erp_core.jobs import JobRegistry, ScheduleRegistry, job, scheduled

from erp_webhooks.config import get_webhook_settings
from erp_webhooks.secrets import UnreadableSecretError, WebhookKeyError
from erp_webhooks.service import (
    CONTENT_GONE,
    EXPIRED,
    STATUS_DEAD,
    STATUS_SUCCEEDED,
    create_delivery,
    get_secret,
    lock_delivery,
    mark_attempt,
    mark_terminal,
    mark_unsent,
    matching_subscriptions,
    prune_deliveries,
)
from erp_webhooks.signing import (
    DELIVERY_HEADER,
    EVENT_HEADER,
    SIGNATURE_HEADER,
    sign_delivery,
)
from erp_webhooks.ssrf import (
    deliver_checked,
    in_webhook_thread,
    normalize_allowed_hosts,
    validate_target_url,
)

logger = logging.getLogger(__name__)

#: Module-local registries: the decorators stamp specs here (not on the
#: process defaults), and ``CoreModule.register`` loads them into the
#: composed registries via ``ctx.jobs.load`` — this keeps worker startup
#: (which composes onto the defaults) free of duplicate registrations.
jobs = JobRegistry()
schedules = ScheduleRegistry()
handlers = EventHandlerRegistry()

__all__ = [
    "DELIVER_JOB",
    "FANOUT_HANDLER",
    "MAX_ATTEMPTS",
    "MAX_BODY_BYTES",
    "RETRY_DELAY_CEILINGS_SECONDS",
    "TEST_EVENT_TYPE",
    "deliver",
    "delivery_backoff",
    "delivery_body",
    "fanout",
    "prune_delivery_log",
    "send_job",
    "should_retry_status",
]

#: ``@on_event`` handler fanning out to matching subscriptions.
FANOUT_HANDLER: Final[str] = "webhooks.fanout"
#: ``@job`` performing one signed delivery attempt.
DELIVER_JOB: Final[str] = "webhooks.deliver"
#: Event type used by the admin "send test event" button.
TEST_EVENT_TYPE: Final[str] = "webhooks.test"
#: Total attempts per delivery (first try + retries) before ``dead``.
MAX_ATTEMPTS: Final[int] = 9
#: Full-jitter delay ceilings between attempts (seconds), attempt ``n``
#: waits ``uniform(0, ceiling[n])`` before try ``n + 1``.
RETRY_DELAY_CEILINGS_SECONDS: Final[tuple[float, ...]] = (
    30.0,
    120.0,
    600.0,
    1800.0,
    3600.0,
    7200.0,
    21600.0,
    43200.0,
)
#: Request bodies beyond this are replaced with a stub (size cap).
MAX_BODY_BYTES: Final[int] = 256 * 1024


async def send_job(
    connection: Any,
    *,
    queue: str,
    handler: str,
    tenant_id: UUID,
    payload: dict[str, Any] | None = None,
    event_id: UUID | None = None,
    delay_seconds: int = 0,
) -> int:
    """Enqueue a job on ``queue`` from any (engine or worker) connection.

    Same body shape as the runner's ``enqueue_job`` so the consumers are
    interchangeable. The queue is one of the kernel's. ``payload`` follows the
    runner convention: the job runs as ``fn(ctx, *payload["args"],
    **payload["kwargs"])``.
    """
    body: dict[str, Any] = {
        "handler": handler,
        "tenant_id": str(tenant_id),
        "payload": dict(payload) if payload else {},
        "attempts": 0,
    }
    if event_id is not None:
        body["event_id"] = str(event_id)
    return await sdk.queue_send(connection, queue, body, delay_seconds=delay_seconds)


def delivery_backoff(failed_attempt: int) -> float:
    """Seconds to wait after ``failed_attempt`` (1-based) before retrying.

    Full jitter: uniform in ``[0, ceiling]`` with the ceiling from
    :data:`RETRY_DELAY_CEILINGS_SECONDS`; attempt ``MAX_ATTEMPTS`` has no
    next try (the delivery goes ``dead`` instead).
    """
    if failed_attempt < 1:
        raise ValueError(f"failed_attempt is 1-based, got {failed_attempt}")
    if failed_attempt > len(RETRY_DELAY_CEILINGS_SECONDS):
        raise ValueError(f"no retry after attempt {failed_attempt}")
    return random.uniform(0, RETRY_DELAY_CEILINGS_SECONDS[failed_attempt - 1])  # noqa: S311 retry jitter, not a secret


def should_retry_status(status_code: int | None) -> bool:
    """Whether an HTTP outcome deserves another attempt.

    Timeouts and connection errors (``None``), ``408``/``425``/``429``
    and ``5xx`` retry; every other ``4xx`` goes ``dead`` — the receiver
    parsed the request and refused it.
    """
    if status_code is None:
        return True
    if status_code in {408, 425, 429}:
        return True
    return 500 <= status_code <= 599


def delivery_body(
    *,
    delivery_id: UUID,
    event_id: UUID,
    event_type: str,
    entity_key: str | None,
    document_id: UUID | None,
    payload: dict[str, Any],
    occurred_at: str,
) -> bytes:
    """Canonical signed body for one delivery (size-capped JSON)."""
    body: dict[str, Any] = {
        "delivery_id": str(delivery_id),
        "event_id": str(event_id),
        "event_type": event_type,
        "entity_key": entity_key,
        "document_id": str(document_id) if document_id is not None else None,
        "payload": payload,
        "occurred_at": occurred_at,
    }
    raw = json.dumps(body, separators=(",", ":"), default=str).encode("utf-8")
    if len(raw) <= MAX_BODY_BYTES:
        return raw
    stub = dict(body)
    stub["payload"] = {
        "truncated": True,
        "reason": f"payload exceeded the {MAX_BODY_BYTES}-byte delivery cap",
    }
    return json.dumps(stub, separators=(",", ":"), default=str).encode("utf-8")


def _next_attempt_at(delay_seconds: float) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=delay_seconds)


@on_event("*", retries=5, backoff="exponential", timeout=60.0, priority=200, registry=handlers)
async def fanout(event: WorkerEvent, ctx: Any) -> None:
    """Fan one outbox event out to every matching subscription.

    Handler registration order (``priority=200``) runs fan-out after
    domain handlers, so a domain handler that crashes and retries does
    not duplicate deliveries: rows are idempotent and jobs carry the
    stable delivery id. An event whose content is gone already is only
    logged: an empty message would tell the receiver nothing. Disabled or
    secret-less subscriptions match nothing here; the API test endpoint explains that case directly.
    """
    connection = ctx.connection
    subscriptions = await matching_subscriptions(
        connection, tenant_id=event.tenant_id, event_type=event.event_type
    )
    for subscription in subscriptions:
        subscription_id = UUID(str(subscription["id"]))
        delivery_id, created = await create_delivery(
            connection,
            tenant_id=event.tenant_id,
            subscription_id=subscription_id,
            event_id=event.event_id,
            event_type=event.event_type,
            payload={
                "entity_key": event.entity_key,
                "document_id": str(event.document_id) if event.document_id is not None else None,
                "payload": event.payload,
            },
            records=event.records,
            emptied=event.emptied,
        )
        if not created or event.emptied:
            continue
        await send_job(
            connection,
            queue="webhooks",
            handler=DELIVER_JOB,
            tenant_id=event.tenant_id,
            payload={"args": [str(delivery_id)]},
            event_id=delivery_id,
        )


@job(
    name=DELIVER_JOB,
    queue="webhooks",
    timeout=30.0,
    retries=2,
    base_delay_seconds=5.0,
    backoff="exponential",
    registry=jobs,
)
async def deliver(ctx: Any, delivery_id: str) -> None:
    """Perform one signed delivery attempt for ``delivery_id``.

    Terminal outcomes (success, dead, superseded) return normally; a
    retryable failure records the attempt and enqueues the next try with
    the :func:`delivery_backoff` delay. The runner-level retry is only a
    crash backstop (the row lock makes a repeated run safe).
    """
    settings = get_webhook_settings()
    allowed = normalize_allowed_hosts(settings.allow_hosts or None)
    connection = ctx.connection
    tenant_id = ctx.tenant_id
    did = UUID(delivery_id)
    row = await lock_delivery(connection, tenant_id=tenant_id, delivery_id=did)
    if row is None:
        logger.warning("deliver: unknown delivery %s; dropping", delivery_id)
        return
    if row["status"] in ("succeeded", "dead"):
        return
    unwanted = _why_not_wanted(row)
    if unwanted is not None:
        await mark_unsent(
            connection,
            tenant_id=ctx.tenant_id,
            delivery_row_id=UUID(str(row["id"])),
            error=unwanted,
        )
        return

    try:
        target = validate_target_url(
            str(row["target_url"]),
            allow_http=settings.allow_http,
            allowed_hosts=allowed,
        )
    except ValueError as exc:
        await mark_unsent(
            connection,
            tenant_id=ctx.tenant_id,
            delivery_row_id=UUID(str(row["id"])),
            error=f"target_url refused at delivery: {exc}",
        )
        return

    try:
        secret = await get_secret(
            connection,
            tenant_id=tenant_id,
            subscription_id=UUID(str(row["subscription_id"])),
            settings=settings,
        )
    except (WebhookKeyError, UnreadableSecretError) as exc:
        # Tried again: the key may be set, or the secret rotated, within the day.
        await _record_failure(
            connection, ctx, row, status_code=None, error=f"not sent: {exc}", response=b""
        )
        return
    if secret is None:
        await mark_unsent(
            connection,
            tenant_id=ctx.tenant_id,
            delivery_row_id=UUID(str(row["id"])),
            error="no secret provisioned for this subscription",
        )
        return

    stored = json.loads(row["payload"])
    inner = stored.get("payload")
    document_raw = stored.get("document_id")
    try:
        document_id = UUID(str(document_raw)) if document_raw else None
    except ValueError:
        document_id = None
    body = delivery_body(
        delivery_id=did,
        event_id=UUID(str(row["event_id"])),
        event_type=str(row["event_type"]),
        entity_key=stored.get("entity_key"),
        document_id=document_id,
        payload=inner if isinstance(inner, dict) else {},
        occurred_at=str(row["created_at"]),
    )
    timestamp = int(time.time())
    headers = {
        SIGNATURE_HEADER: sign_delivery(secret.encode("utf-8"), body, timestamp),
        EVENT_HEADER: str(row["event_type"]),
        DELIVERY_HEADER: str(did),
        "User-Agent": "JustERP-webhooks/1.0",
    }
    try:
        status_code, response = await in_webhook_thread(
            deliver_checked,
            target,
            body,
            headers,
            allowed_hosts=allowed,
        )
    except Exception as exc:  # network, TLS, SSRF refusal, timeout
        await _record_failure(
            connection,
            ctx,
            row,
            status_code=None,
            error=f"{type(exc).__name__}: {exc}",
            response=b"",
        )
        return
    if 200 <= status_code <= 299:
        await mark_terminal(
            connection,
            tenant_id=ctx.tenant_id,
            delivery_row_id=UUID(str(row["id"])),
            status=STATUS_SUCCEEDED,
            status_code=status_code,
            response_body=response,
        )
        return
    await _record_failure(
        connection,
        ctx,
        row,
        status_code=status_code,
        error=f"unexpected HTTP {status_code}",
        response=response,
    )


def _why_not_wanted(row: dict[str, Any]) -> str | None:
    if row["emptied_at"] is not None:
        return CONTENT_GONE
    if not row["subscription_active"]:
        return "subscription is disabled or deleted"
    return EXPIRED if row["expired"] else None


async def _record_failure(
    connection: Any,
    ctx: Any,
    row: dict[str, Any],
    *,
    status_code: int | None,
    error: str,
    response: bytes,
) -> None:
    """Record a failed attempt: retry with backoff or go ``dead``."""
    attempts = int(row["attempts"]) + 1
    delivery_row_id = UUID(str(row["id"]))
    if attempts >= MAX_ATTEMPTS or not should_retry_status(status_code):
        await mark_terminal(
            connection,
            tenant_id=ctx.tenant_id,
            delivery_row_id=delivery_row_id,
            status=STATUS_DEAD,
            status_code=status_code,
            error=error,
            response_body=response,
        )
        return
    delay = delivery_backoff(attempts)
    await mark_attempt(
        connection,
        tenant_id=ctx.tenant_id,
        delivery_row_id=delivery_row_id,
        status_code=status_code,
        error=error,
        response_body=response,
        next_attempt_at=_next_attempt_at(delay),
    )
    await send_job(
        connection,
        queue="webhooks",
        handler=DELIVER_JOB,
        tenant_id=ctx.tenant_id,
        payload={"args": [str(row["delivery_id"])]},
        event_id=None,
        delay_seconds=int(delay),
    )


@scheduled(
    "0 3 * * *",
    name="webhooks.prune",
    queue="default",
    timeout=300.0,
    retries=1,
    while_suspended=True,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=jobs,
    schedule_registry=schedules,
)
async def prune_delivery_log(ctx: Any) -> None:
    """Delete terminal delivery rows past the retention window (daily)."""
    settings = get_webhook_settings()
    deleted = await prune_deliveries(
        ctx.connection,
        tenant_id=ctx.tenant_id,
        retention_days=settings.delivery_log_retention_days,
    )
    logger.info("pruned %d terminal webhook deliveries", deleted)
