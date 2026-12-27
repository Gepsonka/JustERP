"""Attacks on the notification routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

from erp_core.db import engine_transaction_for_job, get_pool
from erp_notifications import service
from isolation_kit import Attack, Call, Company, NoIds, Prepared

API = "/api/v1/notifications"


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
