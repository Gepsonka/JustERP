"""In-app notification inbox (issues #54, #225).

``GET /api/v1/notifications`` lists the caller's own notifications
(keyset paging, unread filter), plus unread count, mark-read,
mark-all-read and delete. Every query is scoped to
``(tenant_id, caller user id)`` — another user's rows (even in the
same tenant) read back as 404, and another tenant's rows are invisible.

The sibling email preference (``GET/PUT .../email-preference``) stores
the per-user opt-out in ``core.user_view_settings`` under the reserved
``("core.Notification", "email")`` key — the same table the view
preferences use, invisible to the generic preferences endpoint (that
key is not a compiled entity view, so it 404s there).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.cursors import decode_time_cursor, encode_time_cursor
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.sdk import NOW, delete, update, update_where
from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from erp_notifications import service as notify_service

router = APIRouter()

_LIST_LIMIT_DEFAULT: Final[int] = 20
_LIST_LIMIT_MAX: Final[int] = 100

_NOTIFICATION_COLUMNS: Final[str] = (
    "id, template, subject, body_text, body_html, link_entity, link_id, link_page,"
    " read_at, created_at, emptied_at"
)


class NotificationItem(BaseModel):
    """One inbox row belonging to the caller."""

    model_config = ConfigDict(extra="ignore")

    id: str
    template: str
    subject: str
    body_text: str
    body_html: str | None = None
    link_entity: str | None = None
    link_id: str | None = None
    link_page: str | None = None
    read_at: str | None = None
    created_at: str
    #: Since when the texts are gone, because a record they quoted was anonymized.
    emptied_at: str | None = None


class NotificationList(BaseModel):
    """One inbox page (keyset: ``next_cursor`` is opaque)."""

    model_config = ConfigDict(extra="forbid")

    items: list[NotificationItem]
    next_cursor: str | None = None


class UnreadCount(BaseModel):
    """Number of unread inbox rows for the caller."""

    model_config = ConfigDict(extra="forbid")

    count: int
    #: The newest row, read or not: another one says that something arrived,
    #: also when the number stayed the same.
    newest_id: str | None = None


class ReadAllResult(BaseModel):
    """How many rows ``read-all`` just marked."""

    model_config = ConfigDict(extra="forbid")

    marked: int


class EmailPreference(BaseModel):
    """Whether the caller receives notification emails (opt-out)."""

    model_config = ConfigDict(extra="forbid")

    email_enabled: bool


class EmailPreferencePut(BaseModel):
    """Replace the caller's email preference."""

    model_config = ConfigDict(extra="forbid")

    email_enabled: bool = Field()


def _caller_user_id(ctx: CurrentContext) -> UUID:
    try:
        return UUID(ctx.user_id)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Unrecognized caller identity for {ctx.tenant_id!r}",
            field_errors=[{"field": "user_id", "message": "caller identity is not a UUID"}],
        ) from exc


def _item(row: Any) -> NotificationItem:
    return NotificationItem(
        id=str(row["id"]),
        template=str(row["template"]),
        subject=str(row["subject"]),
        body_text=str(row["body_text"]),
        body_html=str(row["body_html"]) if row["body_html"] is not None else None,
        link_entity=str(row["link_entity"]) if row["link_entity"] is not None else None,
        link_id=str(row["link_id"]) if row["link_id"] is not None else None,
        link_page=str(row["link_page"]) if row["link_page"] is not None else None,
        read_at=row["read_at"].isoformat() if row["read_at"] is not None else None,
        created_at=row["created_at"].isoformat(),
        emptied_at=row["emptied_at"].isoformat() if row["emptied_at"] is not None else None,
    )


@router.get(
    "",
    response_model=NotificationList,
    summary="List the caller's notifications (newest first)",
    responses={
        400: {"description": "Bad limit or cursor."},
    },
)
async def list_notifications(
    ctx: CurrentContext,
    tx: TransactionContext,
    limit: Annotated[int, Query(ge=1, le=_LIST_LIMIT_MAX)] = _LIST_LIMIT_DEFAULT,
    cursor: Annotated[str | None, Query()] = None,
    unread_only: Annotated[bool, Query()] = False,
) -> NotificationList:
    """Return one inbox page for the caller (never another user's rows)."""
    user_id = _caller_user_id(ctx)
    since_at: datetime | None = None
    since_id: UUID | None = None
    if cursor is not None:
        since_at, since_id = decode_time_cursor(cursor)
    clauses = ["user_id = $2"]
    args: list[Any] = [ctx.tenant_id, user_id]
    if unread_only:
        clauses.append("read_at IS NULL")
    if since_at is not None and since_id is not None:
        args.extend([since_at, since_id])
        at_param = len(args) - 1
        id_param = len(args)
        clauses.append(f"(created_at, id) < (${at_param}, ${id_param})")
    args.append(limit + 1)
    rows = await tx.connection.fetch(
        f"SELECT {_NOTIFICATION_COLUMNS} FROM notifications.notification"
        f" WHERE tenant_id = $1::uuid AND {' AND '.join(clauses)}"
        f" ORDER BY created_at DESC, id DESC LIMIT ${len(args)}",
        *args,
    )
    page = list(rows[:limit])
    next_cursor = (
        encode_time_cursor(page[-1]["created_at"], page[-1]["id"]) if len(rows) > limit else None
    )
    return NotificationList(items=[_item(row) for row in page], next_cursor=next_cursor)


@router.get(
    "/unread-count",
    response_model=UnreadCount,
    summary="Count the caller's unread notifications",
)
async def unread_count(ctx: CurrentContext, tx: TransactionContext) -> UnreadCount:
    """Return the caller's unread badge number."""
    user_id = _caller_user_id(ctx)
    row = await tx.connection.fetchrow(
        "SELECT (SELECT count(*) FROM notifications.notification"
        "         WHERE tenant_id = $1::uuid AND user_id = $2 AND read_at IS NULL) AS count,"
        "       (SELECT id FROM notifications.notification"
        "         WHERE tenant_id = $1::uuid AND user_id = $2"
        "         ORDER BY created_at DESC, id DESC LIMIT 1) AS newest_id",
        ctx.tenant_id,
        user_id,
    )
    newest = row["newest_id"]
    return UnreadCount(count=row["count"], newest_id=None if newest is None else str(newest))


@router.get(
    "/email-preference",
    response_model=EmailPreference,
    summary="Read the caller's email notification preference",
)
async def read_email_preference(ctx: CurrentContext, tx: TransactionContext) -> EmailPreference:
    """Email is on unless the caller opted out (issue #54)."""
    user_id = _caller_user_id(ctx)
    opted_out = await notify_service.email_opted_out(
        tx.connection, tenant_id=UUID(ctx.tenant_id), user_id=user_id
    )
    return EmailPreference(email_enabled=not opted_out)


@router.put(
    "/email-preference",
    response_model=EmailPreference,
    summary="Turn the caller's notification emails on or off",
)
async def write_email_preference(
    body: EmailPreferencePut, ctx: CurrentContext, tx: TransactionContext
) -> EmailPreference:
    """Persist the caller's opt-out; the email job checks it at send time."""
    user_id = _caller_user_id(ctx)
    await notify_service.set_email_opt_out(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        user_id=user_id,
        opted_out=not body.email_enabled,
    )
    return EmailPreference(email_enabled=body.email_enabled)


@router.post(
    "/read-all",
    response_model=ReadAllResult,
    summary="Mark all of the caller's notifications read",
)
async def mark_all_read(ctx: CurrentContext, tx: TransactionContext) -> ReadAllResult:
    """Mark every unread row of the caller read; returns how many."""
    user_id = _caller_user_id(ctx)
    rows = await update_where(
        tx.connection,
        notify_service.NOTIFICATION,
        {"read_at": NOW},
        {"user_id": user_id, "read_at": None},
        tenant_id=ctx.tenant_id,
    )
    return ReadAllResult(marked=len(rows))


@router.post(
    "/{notification_id}/read",
    response_model=NotificationItem,
    summary="Mark one notification read",
    responses={
        404: {"description": "Unknown id (or another user's notification)."},
    },
)
async def mark_read(
    notification_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> NotificationItem:
    """Mark one of the caller's rows read; foreign ids 404."""
    user_id = _caller_user_id(ctx)
    row = await update(
        tx.connection,
        notify_service.NOTIFICATION,
        notification_id,
        {"read_at": NOW},
        where={"user_id": user_id},
        tenant_id=ctx.tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown notification {notification_id}")
    return _item(row)


@router.delete(
    "/{notification_id}",
    status_code=204,
    summary="Delete one notification",
    responses={
        404: {"description": "Unknown id (or another user's notification)."},
    },
)
async def delete_notification(
    notification_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Delete one of the caller's rows; foreign ids 404."""
    user_id = _caller_user_id(ctx)
    deleted = await delete(
        tx.connection,
        notify_service.NOTIFICATION,
        notification_id,
        where={"user_id": user_id},
        tenant_id=ctx.tenant_id,
    )
    if deleted is None:
        raise errors.NotFound(f"Unknown notification {notification_id}")
