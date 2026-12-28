"""Notification email delivery (issue #54).

- ``notifications.send_email`` — a ``@job`` on the ``default`` queue
  performing one send attempt for a ``notifications.notification_email`` row. It
  owns its retry schedule (below) instead of the runner's: on failure it
  records the attempt and enqueues the next try with the computed
  delay; on success or exhaustion it goes terminal. The row is locked
  per attempt, so concurrent runs serialize and crashes simply leave
  the row for the next attempt.

Retry schedule (full jitter, ceilings shown; :func:`email_backoff`):

- attempt 1 → 2: 1m; 2 → 3: 5m; 3 → 4: 30m; 4 → 5: 2h; 5 → 6: 8h.

Six attempts total, then ``dead``. Connection errors, ``4xx`` transient SMTP
replies and a sign-in service that can't say the address retry; ``5xx``
permanent refusals go ``dead`` immediately (the relay understood the message
and refused it).
"""

from __future__ import annotations

import asyncio
import logging
import random
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.events import EventHandlerRegistry
from erp_core.jobs import JobRegistry, ScheduleRegistry, job, scheduled
from erp_core.sdk import NOW, In, Increment, Lt, NowMinus, delete_where, update

from erp_notifications import service as notify_service
from erp_notifications.config import get_smtp_settings
from erp_notifications.queue import enqueue_email_job

logger = logging.getLogger(__name__)

#: Module-local registries: the decorators stamp specs here (not on the
#: process defaults), and ``NotificationsModule.register`` loads them into the
#: composed registries via ``ctx.jobs.load``.
jobs = JobRegistry()
schedules = ScheduleRegistry()
handlers = EventHandlerRegistry()

__all__ = [
    "EMAIL_RETENTION_DAYS",
    "MAX_ATTEMPTS",
    "RETRY_DELAY_CEILINGS_SECONDS",
    "SEND_JOB",
    "deliver_email_message",
    "email_backoff",
    "prune_emails",
    "send_email",
    "should_retry_smtp",
]

#: ``@job`` performing one email send attempt.
SEND_JOB: Final[str] = "notifications.send_email"
#: Total attempts per email (first try + retries) before ``dead``.
MAX_ATTEMPTS: Final[int] = 6
#: Full-jitter delay ceilings between attempts (seconds), attempt ``n``
#: waits ``uniform(0, ceiling[n])`` before try ``n + 1``.
RETRY_DELAY_CEILINGS_SECONDS: Final[tuple[float, ...]] = (
    60.0,
    300.0,
    1800.0,
    7200.0,
    28800.0,
)
#: Terminal email rows older than this are pruned (daily schedule).
EMAIL_RETENTION_DAYS: Final[int] = 90


def email_backoff(failed_attempt: int) -> float:
    """Seconds to wait after ``failed_attempt`` (1-based) before retrying.

    Full jitter: uniform in ``[0, ceiling]`` with the ceiling from
    :data:`RETRY_DELAY_CEILINGS_SECONDS`; attempt ``MAX_ATTEMPTS`` has no
    next try (the email goes ``dead`` instead).
    """
    if failed_attempt < 1:
        raise ValueError(f"failed_attempt is 1-based, got {failed_attempt}")
    if failed_attempt > len(RETRY_DELAY_CEILINGS_SECONDS):
        raise ValueError(f"no retry after attempt {failed_attempt}")
    return random.uniform(0, RETRY_DELAY_CEILINGS_SECONDS[failed_attempt - 1])  # noqa: S311 retry jitter, not a secret


def should_retry_smtp(error: BaseException) -> bool:
    """Whether an SMTP failure deserves another attempt.

    Connection errors, timeouts and transient (``4xx``) replies retry;
    permanent (``5xx``) refusals go ``dead`` — the relay parsed the
    message and refused it, so retrying would repeat the refusal.
    """
    if isinstance(error, smtplib.SMTPResponseException):
        return 400 <= error.smtp_code < 500
    return isinstance(error, (smtplib.SMTPException, OSError, TimeoutError, ConnectionError))


def _check_header_value(value: str, *, field: str) -> str:
    """Reject header-injection newlines (defense in depth at send time)."""
    if "\r" in value or "\n" in value:
        raise ValueError(f"email {field} must not contain newlines")
    return value


def deliver_email_message(
    *,
    host: str,
    port: int,
    username: str | None,
    password: str | None,
    use_starttls: bool,
    timeout_seconds: float,
    from_address: str,
    to_address: str,
    subject: str,
    body_text: str,
    body_html: str | None,
) -> None:
    """Send one message through the relay (blocking; run in a thread)."""
    _check_header_value(from_address, field="from address")
    _check_header_value(to_address, field="address")
    _check_header_value(subject, field="subject")
    message = EmailMessage()
    message["From"] = formataddr(("JustERP", from_address))
    message["To"] = to_address
    message["Subject"] = subject
    message.set_content(body_text)
    if body_html is not None:
        message.add_alternative(body_html, subtype="html")
    with smtplib.SMTP(host, port, timeout=timeout_seconds) as client:
        client.ehlo()
        if use_starttls:
            client.starttls()
            client.ehlo()
        if username:
            client.login(username, password or "")
        client.send_message(message)


async def _lock_email(connection: Any, *, tenant_id: UUID, email_id: UUID) -> Any | None:
    """Lock one outbox row for this attempt (serializes concurrent runs)."""
    return await connection.fetchrow(
        "SELECT id, tenant_id, notification_id, to_user_id, subject,"
        " body_text, body_html, status, attempts, emptied_at"
        " FROM notifications.notification_email WHERE id = $1 AND tenant_id = $2 FOR UPDATE",
        email_id,
        tenant_id,
    )


async def _mark_terminal(
    connection: Any,
    *,
    tenant_id: UUID,
    email_id: UUID,
    status: str,
    error: str | None = None,
) -> None:
    await update(
        connection,
        notify_service.NOTIFICATION_EMAIL,
        email_id,
        {
            "status": status,
            "attempts": Increment(1),
            "last_error": error,
            "next_attempt_at": None,
            "updated_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def _mark_attempt(
    connection: Any, *, tenant_id: UUID, email_id: UUID, error: str, next_attempt_at: datetime
) -> None:
    await update(
        connection,
        notify_service.NOTIFICATION_EMAIL,
        email_id,
        {
            "status": "failed",
            "attempts": Increment(1),
            "last_error": error[:500],
            "next_attempt_at": next_attempt_at,
            "updated_at": NOW,
        },
        tenant_id=tenant_id,
    )


async def _record_failure(
    connection: Any,
    ctx: Any,
    row: Any,
    *,
    error: BaseException,
) -> None:
    """Record a failed attempt: retry with backoff or go ``dead``."""
    attempts = int(row["attempts"]) + 1
    may_pass = isinstance(error, errors.IntegrationError) or should_retry_smtp(error)
    email_id = UUID(str(row["id"]))
    safe_error = f"{type(error).__name__}: {getattr(error, 'smtp_code', '')}{error}".strip()[:500]
    if attempts >= MAX_ATTEMPTS or not may_pass:
        await _mark_terminal(
            connection,
            tenant_id=ctx.tenant_id,
            email_id=email_id,
            status="dead",
            error=safe_error,
        )
        return
    delay = email_backoff(attempts)
    await _mark_attempt(
        connection,
        tenant_id=ctx.tenant_id,
        email_id=email_id,
        error=safe_error,
        next_attempt_at=datetime.now(UTC) + timedelta(seconds=delay),
    )
    await enqueue_email_job(
        connection,
        queue="default",
        handler=SEND_JOB,
        tenant_id=ctx.tenant_id,
        payload={"args": [str(email_id)]},
        event_id=None,
        delay_seconds=int(delay),
    )


async def _why_not_sent(connection: Any, row: Any) -> str | None:
    """The reason to give the email up before anyone asks for its address."""
    if row["emptied_at"] is not None:
        return "its content was removed before it was sent"
    if await notify_service.email_opted_out(
        connection, tenant_id=row["tenant_id"], user_id=row["to_user_id"]
    ):
        return "recipient opted out of email notifications"
    return None


@job(
    name=SEND_JOB,
    queue="default",
    timeout=120.0,
    retries=2,
    base_delay_seconds=5.0,
    backoff="exponential",
    registry=jobs,
)
async def send_email(ctx: Any, email_id: str) -> None:
    """Perform one email send attempt for ``email_id``.

    Terminal outcomes (sent, dead, superseded) return normally; a
    retryable failure records the attempt and enqueues the next try with
    the :func:`email_backoff` delay. The runner-level retry is only a
    crash backstop (the row lock makes a repeated run safe).
    """
    connection = ctx.connection
    tenant_id = ctx.tenant_id
    eid = UUID(email_id)
    row = await _lock_email(connection, tenant_id=tenant_id, email_id=eid)
    if row is None:
        logger.warning("send_email: unknown email %s; dropping", email_id)
        return
    if row["status"] in ("sent", "dead"):
        return
    if refused := await _why_not_sent(connection, row):
        await _mark_terminal(
            connection, tenant_id=tenant_id, email_id=eid, status="dead", error=refused
        )
        return

    try:
        address = await notify_service.recipient_email(
            connection, tenant_id=tenant_id, user_id=row["to_user_id"]
        )
    except errors.IntegrationError as exc:  # the sign-in service is away
        await _record_failure(connection, ctx, row, error=exc)
        return
    if not address or "\r" in address or "\n" in address:
        await _mark_terminal(
            connection,
            tenant_id=tenant_id,
            email_id=eid,
            status="dead",
            error="no email address for this user",
        )
        return
    await update(
        connection,
        notify_service.NOTIFICATION_EMAIL,
        eid,
        {"to_email": address},
        tenant_id=tenant_id,
    )

    settings = get_smtp_settings()
    try:
        await asyncio.to_thread(
            deliver_email_message,
            host=settings.host,
            port=settings.port,
            username=settings.username,
            password=settings.password.get_secret_value() if settings.password else None,
            use_starttls=settings.use_starttls,
            timeout_seconds=settings.timeout_seconds,
            from_address=settings.from_address,
            to_address=address,
            subject=str(row["subject"]),
            body_text=str(row["body_text"]),
            body_html=str(row["body_html"]) if row["body_html"] is not None else None,
        )
    except Exception as exc:  # network, TLS, auth, SMTP refusal
        await _record_failure(connection, ctx, row, error=exc)
        return
    await _mark_terminal(connection, tenant_id=tenant_id, email_id=eid, status="sent")


@scheduled(
    "0 4 * * *",
    name="notifications.prune",
    queue="default",
    timeout=300.0,
    retries=1,
    while_suspended=True,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=jobs,
    schedule_registry=schedules,
)
async def prune_emails(ctx: Any) -> None:
    """Delete terminal email rows past the retention window (daily)."""
    deleted = await delete_where(
        ctx.connection,
        notify_service.NOTIFICATION_EMAIL,
        {
            "status": In(["sent", "dead"]),
            "updated_at": Lt(NowMinus(timedelta(days=EMAIL_RETENTION_DAYS))),
        },
        tenant_id=ctx.tenant_id,
    )
    logger.info("pruned %d terminal notification emails", len(deleted))
