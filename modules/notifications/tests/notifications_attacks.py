"""Attacks on the notification routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from erp_core.db import engine_transaction_for_job, get_pool
from erp_notifications import alerts, delivery, service
from erp_notifications.config import get_smtp_settings
from isolation_kit import Attack, Call, Company, IdlessJob, Job, NoIds, Prepared

API = "/api/v1/notifications"
ENVIRONMENT = {
    "JUSTERP_SMTP_HOST": "smtp.invalid",
    "JUSTERP_SMTP_FROM_ADDRESS": "erp@test.example",
}
#: Read once per process: dropped so the server above is seen.
CACHES = (get_smtp_settings,)
#: The mail the send job handed over, instead of a server.
MAIL: list[Any] = []


def _keep_mail(**message: Any) -> None:
    MAIL.append(message["to_address"])


PATCHES = ((delivery, "deliver_email_message", _keep_mail),)


async def _inbox_entry(c: Company) -> str:
    """An unread notification of the company's administrator."""
    async with engine_transaction_for_job(tenant_id=c.tenant_id, pool=await get_pool()) as tx:
        result = await service.notify(
            tx.connection,
            tenant_id=c.tenant_id,
            template="comment_mentioned",
            context={
                "commenter": c.unique("who-"),
                "document_label": c.unique("doc-"),
                "excerpt": c.marker,
            },
            recipients=[c.user_id],
        )
    return str(result.notifications[0]["id"])


async def _one(c: Company) -> Prepared:
    return Prepared(
        ids={"notification": await _inbox_entry(c)},
        call=lambda i: Call(path={"notification_id": i["notification"]}),
    )


async def _inbox(c: Company) -> Prepared:
    await _inbox_entry(c)
    return Prepared(call=lambda _i: Call())


async def _preference(c: Company) -> Prepared:
    return Prepared(call=lambda _i: Call(json={"email_enabled": False}))


ROUTES = [
    Attack(f"POST {API}/{{notification_id}}/read", _one),
    Attack(f"DELETE {API}/{{notification_id}}", _one),
    NoIds(f"GET {API}", "the caller's inbox", _inbox),
    NoIds(f"GET {API}/unread-count", "the caller's inbox", _inbox),
    NoIds(f"POST {API}/read-all", "the caller's inbox", _inbox),
    NoIds(f"GET {API}/email-preference", "the caller's own setting"),
    NoIds(f"PUT {API}/email-preference", "the caller's own setting", _preference),
]


async def _queued_email(c: Company) -> str:
    """An email to the company's administrator that is not sent yet."""
    # A route attack turns A's email off.
    await c.ok("PUT", f"{API}/email-preference", json={"email_enabled": True})
    async with engine_transaction_for_job(tenant_id=c.tenant_id, pool=await get_pool()) as tx:
        await service.notify(
            tx.connection,
            tenant_id=c.tenant_id,
            template="comment_mentioned",
            context={
                "commenter": c.unique("who-"),
                "document_label": c.unique("doc-"),
                "excerpt": c.marker,
            },
            recipients=[c.user_id],
            channels=["email"],
        )
        return str(
            await tx.connection.fetchval(
                "SELECT id FROM notifications.notification_email"
                " WHERE tenant_id = $1 AND status = 'queued' ORDER BY created_at DESC LIMIT 1",
                c.tenant_id,
            )
        )


JOBS = [
    Job(delivery.send_email, _queued_email, outbox=MAIL),
    IdlessJob(alerts.warn_invalid_workflow, "takes the name of a record type"),
    IdlessJob(alerts.announce_workflow_steps, "takes the name of a record type"),
]
