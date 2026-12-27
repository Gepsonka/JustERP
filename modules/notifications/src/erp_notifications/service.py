"""The ``notifications.send`` feature implementation (issues #54, #225).

One function, callable from hooks, controllers, jobs and services:
resolves recipients (users, a role, or both), renders the template and
writes one ``notifications.notification`` row per recipient inside the caller's
transaction — so a rollback removes the notifications too. Email
delivery never happens inline: each email-channel recipient gets one
``notifications.notification_email`` row plus a ``notifications.send_email`` job
enqueued in the same transaction, and the worker sends it afterwards.

Tenant isolation: recipients must hold a role in the caller's tenant.
Another tenant's user id is refused with a ``ValidationError`` naming
the id (never the reason's details).
"""

from __future__ import annotations

import json
import logging
import re as _re
from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import (
    ANY_RECORD,
    NOW,
    Excluded,
    Table,
    insert,
    insert_many,
    keeps_copies,
    member_emails,
    record_name,
    upsert,
)
from erp_core.tables import USER_VIEW_SETTINGS

from erp_notifications import defaults, templates
from erp_notifications.queue import enqueue_email_job


async def recipient_email(connection: Any, *, tenant_id: UUID, user_id: UUID) -> str | None:
    """A member's address from the sign-in service (was ``notifications.recipient_email``).

    Only a user holding a role in ``tenant_id`` gets one: never another
    tenant's member, never a stranger (issue #362; :func:`erp_core.sdk.member_emails`).
    """
    return (await member_emails(connection, tenant_id, [user_id])).get(user_id)


__all__ = [
    "CHANNEL_EMAIL",
    "CHANNEL_IN_APP",
    "EMAIL_PREFERENCE_ENTITY",
    "EMAIL_PREFERENCE_VIEW",
    "MAX_RECIPIENTS_PER_CALL",
    "NotifyResult",
    "email_opted_out",
    "notify",
    "recipient_email",
    "resolve_template",
    "set_email_opt_out",
]

#: Notify channels (template ``channels`` and the ``channels=`` argument).
CHANNEL_IN_APP: Final[str] = "in_app"
CHANNEL_EMAIL: Final[str] = "email"
_CHANNELS: Final[frozenset[str]] = frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL})

#: Per-call recipient cap (documented; a broadcast is a loop, not one call).
MAX_RECIPIENTS_PER_CALL: Final[int] = 100

#: Per-user email opt-out lives in the existing per-user settings entity
#: (``core.user_view_settings`` keyed ``(tenant, user, entity, view)``):
#: this reserved key never collides with a real entity view because the
#: preferences API 404s unknown entities before touching the table.
EMAIL_PREFERENCE_ENTITY: Final[str] = "core.Notification"
EMAIL_PREFERENCE_VIEW: Final[str] = "email"

NOTIFY_JOB: Final[str] = "notifications.send_email"

NOTIFICATION_TEMPLATE: Final = Table(
    "notifications.notification_template",
    columns=(
        "name",
        "template_key",
        "subject",
        "body_text",
        "body_html",
        "channels",
        "link_entity",
        "version",
        "modified_at",
    ),
)
NOTIFICATION: Final = Table(
    "notifications.notification",
    columns=(
        "user_id",
        "template",
        "subject",
        "body_text",
        "body_html",
        "link_entity",
        "link_id",
        "link_page",
        "read_at",
        "records",
        "emptied_at",
        "created_at",
    ),
)
NOTIFICATION_EMAIL: Final = Table(
    "notifications.notification_email",
    columns=(
        "notification_id",
        "to_user_id",
        "to_email",
        "subject",
        "body_text",
        "body_html",
        "status",
        "attempts",
        "last_error",
        "next_attempt_at",
        "records",
        "emptied_at",
        "created_at",
        "updated_at",
    ),
)
_NO_TEXT: Final = {"subject": "", "body_text": "", "body_html": None}
keeps_copies(NOTIFICATION, instead=_NO_TEXT)
keeps_copies(NOTIFICATION_EMAIL, instead={**_NO_TEXT, "last_error": None})

#: ``link_entity`` values become frontend record links
#: (``/app/{entity}/{id}``), so they must be plain entity keys.
_LINK_ENTITY_RE: Final[str] = r"^[A-Za-z][\w.]*$"

_LINK_ENTITY_PATTERN: Final[_re.Pattern[str]] = _re.compile(_LINK_ENTITY_RE)

#: ``link_page`` is followed as it is, so it can only be a path inside the app.
_LINK_PAGE_PATTERN: Final[_re.Pattern[str]] = _re.compile(r"(/[A-Za-z0-9_.-]+)+")


class NotifyResult:
    """What one ``notify`` call created (in-transaction row ids)."""

    __slots__ = ("emails", "notifications")

    def __init__(
        self,
        notifications: list[dict[str, Any]],
        emails: list[dict[str, Any]],
    ) -> None:
        #: One ``{"id", "user_id"}`` per in-app row.
        self.notifications = notifications
        #: One ``{"id", "user_id", "status"}`` per email outbox row.
        self.emails = emails

    @property
    def ids(self) -> list[UUID]:
        """Ids of the in-app rows this call created."""
        ids: list[UUID] = [row["id"] for row in self.notifications]
        return ids


def _check_subject(subject: str, *, template_key: str) -> str:
    """Truncate the rendered subject; reject header-injection newlines."""
    if "\r" in subject or "\n" in subject:
        raise errors.ValidationError(
            f"Notification {template_key!r} subject must not contain newlines",
            field_errors=[{"field": "subject", "message": "must not contain newlines"}],
        )
    return subject[: templates.MAX_SUBJECT_CHARS]


async def _member_user_ids(
    connection: Any, *, tenant_id: UUID, user_ids: Sequence[UUID]
) -> list[UUID]:
    """Keep only ids holding a role in the tenant; refuse strangers."""
    rows = await connection.fetch(
        "SELECT user_id FROM core.user_role WHERE tenant_id = $1 AND user_id = ANY($2::uuid[])",
        tenant_id,
        list(user_ids),
    )
    members = {row["user_id"] for row in rows}
    for user_id in user_ids:
        if user_id not in members:
            raise errors.ValidationError(
                f"Cannot notify {user_id}: not a member of this tenant",
                field_errors=[
                    {"field": "recipients", "message": f"{user_id} is not a tenant member"}
                ],
            )
    return list(user_ids)


async def _role_user_ids(connection: Any, *, tenant_id: UUID, role: str) -> list[UUID]:
    """Every current member holding ``role`` in the tenant."""
    rows = await connection.fetch(
        "SELECT ur.user_id AS user_id FROM core.user_role ur"
        " JOIN core.role r ON r.id = ur.role_id AND r.tenant_id = ur.tenant_id"
        " WHERE ur.tenant_id = $1 AND r.name = $2",
        tenant_id,
        role,
    )
    return [row["user_id"] for row in rows]


def _coerce_user_ids(raw: Any, *, field: str) -> list[UUID]:
    """Parse one user id or a list of them; reject anything else."""
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    parsed: list[UUID] = []
    for item in items:
        try:
            parsed.append(item if isinstance(item, UUID) else UUID(str(item)))
        except (ValueError, AttributeError, TypeError) as exc:
            raise errors.ValidationError(
                f"Invalid {field}: {item!r} is not a user id",
                field_errors=[{"field": field, "message": f"{item!r} is not a user id"}],
            ) from exc
    return parsed


async def resolve_template(connection: Any, *, tenant_id: UUID, key: str) -> dict[str, Any]:
    """Tenant override first, shipped YAML default second (issue #54).

    Returns ``{"subject", "body_text", "body_html", "channels",
    "link_entity"}``. Unknown keys raise ``ValidationError`` naming the
    key so a typo'd ``template=`` fails fast instead of silently
    sending nothing.
    """
    row = await connection.fetchrow(
        "SELECT subject, body_text, body_html, channels, link_entity"
        " FROM notifications.notification_template"
        " WHERE tenant_id = $1 AND template_key = $2 AND deleted_at IS NULL",
        tenant_id,
        key,
    )
    if row is not None:
        return {
            "subject": row["subject"],
            "body_text": row["body_text"],
            "body_html": row["body_html"],
            "channels": list(row["channels"] or []),
            "link_entity": row["link_entity"],
        }
    default = defaults.get_default_template(key)
    if default is None:
        raise errors.ValidationError(
            f"Unknown notification template {key!r}",
            field_errors=[{"field": "template", "message": f"unknown template {key!r}"}],
        )
    channels = default.get("channels", [CHANNEL_IN_APP])
    return {
        "subject": str(default.get("subject", "")),
        "body_text": str(default.get("body_text", "")),
        "body_html": default.get("body_html"),
        "channels": [str(item) for item in channels],
        "link_entity": default.get("link_entity"),
    }


async def _theme_for_email(connection: Any, tenant_id: UUID) -> dict[str, Any]:
    """Tenant brand tokens for notification templates (issue #109).

    A corrupt stored theme row degrades to the built-in tokens (logged)
    instead of failing the send. Infrastructure errors propagate: after
    a Postgres error the transaction is already aborted, so swallowing
    them would only hide the real failure.
    """
    from erp_core.metadata.theme import (
        ThemeValidationError,
        brand_tokens,
        fetch_theme_layers,
    )

    tenant_layer, _ = await fetch_theme_layers(connection, tenant_id=tenant_id)
    try:
        return brand_tokens(tenant_layer, None)
    except (ThemeValidationError, errors.ValidationError) as exc:
        logging.getLogger(__name__).warning(
            "notification theme layer invalid for tenant %s; using built-in: %s",
            tenant_id,
            exc,
        )
        return {"id": "justerp", "name": "JustERP", "company_id": None, "colors": {}}


async def email_opted_out(connection: Any, *, tenant_id: UUID, user_id: UUID) -> bool:
    """Whether the user disabled email notifications (default enabled)."""
    row = await connection.fetchrow(
        "SELECT settings FROM core.user_view_settings"
        " WHERE tenant_id = $1 AND user_id = $2 AND entity_key = $3 AND view_type = $4",
        tenant_id,
        user_id,
        EMAIL_PREFERENCE_ENTITY,
        EMAIL_PREFERENCE_VIEW,
    )
    if row is None:
        return False
    raw = row["settings"]
    try:
        settings = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError, AttributeError):
        return False
    return bool(settings.get("email_enabled") is False)


async def set_email_opt_out(
    connection: Any, *, tenant_id: UUID, user_id: UUID, opted_out: bool
) -> None:
    """Persist the user's email preference (upsert, caller-scoped)."""
    settings = json.dumps({"email_enabled": not opted_out}, sort_keys=True)
    await upsert(
        connection,
        USER_VIEW_SETTINGS,
        {
            "name": f"{user_id}/{EMAIL_PREFERENCE_ENTITY}/{EMAIL_PREFERENCE_VIEW}",
            "user_id": user_id,
            "entity_key": EMAIL_PREFERENCE_ENTITY,
            "view_type": EMAIL_PREFERENCE_VIEW,
            "settings": settings,
            "created_by": user_id,
        },
        conflict=["user_id", "entity_key", "view_type"],
        update={"settings": Excluded(), "modified_at": NOW, "modified_by": user_id},
        tenant_id=tenant_id,
    )


async def notify(
    connection: Any,
    *,
    tenant_id: UUID,
    template: str,
    context: Mapping[str, Any] | None = None,
    recipients: Sequence[Any] | None = None,
    user: Any | None = None,
    role: str | None = None,
    channels: Sequence[str] | None = None,
    link_entity: str | None = None,
    link_id: Any | None = None,
    link_page: str | None = None,
    records: Sequence[str] | None = None,
) -> NotifyResult:
    """Create notifications for tenant members (issue #54).

    ``recipients`` (ids), ``user`` (one id) and ``role`` (every current
    member holding it) union into the recipient set — at least one is
    required. At most :data:`MAX_RECIPIENTS_PER_CALL` recipients per
    call. In-app rows are created in this transaction; email rows are
    queued with a ``notifications.send_email`` job each, sent later by
    the worker. ``link_id`` accepts any UUID-like value. ``link_page`` leads
    to a page of the app (such as ``/app/files``) instead of a record.

    ``records`` names the records that the text may quote
    (``erp_core.sdk.record_name``): the text goes when one of them is
    anonymized. Without it that is the linked document, or any record when
    there is no link. Pass ``()`` when the text quotes none.
    """
    wanted: list[UUID] = []
    if recipients is not None:
        wanted.extend(_coerce_user_ids(recipients, field="recipients"))
    if user is not None:
        wanted.extend(_coerce_user_ids(user, field="user"))
    role_ids: list[UUID] = []
    if role is not None:
        if not isinstance(role, str) or not role.strip():
            raise errors.ValidationError(
                "Invalid role: must be a non-empty role name",
                field_errors=[{"field": "role", "message": "must be a non-empty role name"}],
            )
        role_ids = await _role_user_ids(connection, tenant_id=tenant_id, role=role.strip())
        if not role_ids:
            raise errors.ValidationError(
                f"Invalid role: no members hold {role.strip()!r} in this tenant",
                field_errors=[{"field": "role", "message": f"no members hold {role.strip()!r}"}],
            )
        wanted.extend(role_ids)
    seen: list[UUID] = list(dict.fromkeys(wanted))
    if not seen:
        raise errors.ValidationError(
            "Notification needs a recipient: pass recipients, user or role",
            field_errors=[{"field": "recipients", "message": "at least one recipient is required"}],
        )
    if len(seen) > MAX_RECIPIENTS_PER_CALL:
        raise errors.ValidationError(
            f"Too many recipients: at most {MAX_RECIPIENTS_PER_CALL} per call",
            field_errors=[
                {
                    "field": "recipients",
                    "message": f"at most {MAX_RECIPIENTS_PER_CALL} recipients per call",
                }
            ],
        )
    members = await _member_user_ids(connection, tenant_id=tenant_id, user_ids=seen)

    resolved = await resolve_template(connection, tenant_id=tenant_id, key=template)
    wanted_channels = (
        [str(item) for item in channels] if channels is not None else list(resolved["channels"])
    )
    unknown = [item for item in wanted_channels if item not in _CHANNELS]
    if unknown:
        raise errors.ValidationError(
            f"Unknown notification channels: {', '.join(sorted(unknown))}",
            field_errors=[{"field": "channels", "message": "must be 'in_app' and/or 'email'"}],
        )
    if not wanted_channels:
        raise errors.ValidationError(
            "Notification needs a channel: pass channels or set them on the template",
            field_errors=[{"field": "channels", "message": "at least one channel is required"}],
        )

    entity = link_entity if link_entity is not None else resolved["link_entity"]
    if entity is not None and _LINK_ENTITY_PATTERN.match(str(entity)) is None:
        raise errors.ValidationError(
            f"Invalid link_entity: {entity!r} is not an entity key",
            field_errors=[{"field": "link_entity", "message": "must be an entity key"}],
        )
    if link_page is not None and _LINK_PAGE_PATTERN.fullmatch(link_page) is None:
        raise errors.ValidationError(
            f"Invalid link_page: {link_page!r} is not a page of the app",
            field_errors=[{"field": "link_page", "message": "must be a path such as /app/files"}],
        )
    parsed_link_id: UUID | None = None
    if link_id is not None:
        try:
            parsed_link_id = link_id if isinstance(link_id, UUID) else UUID(str(link_id))
        except (ValueError, AttributeError, TypeError) as exc:
            raise errors.ValidationError(
                f"Invalid link_id: {link_id!r} is not a document id",
                field_errors=[{"field": "link_id", "message": f"{link_id!r} is not a document id"}],
            ) from exc

    if records is None:
        linked = entity is not None and parsed_link_id is not None
        records = [record_name(str(entity), str(parsed_link_id)) if linked else ANY_RECORD]

    mapping: Mapping[str, Any] = context or {}
    if "theme" not in mapping:
        # Letterhead brand tokens (issue #109, §17.7): every notification
        # template can use ``theme.colors`` without callers threading it
        # through. An explicit caller ``theme`` wins; a bad stored row
        # degrades to the built-in theme instead of blocking the send.
        mapping = {**mapping, "theme": await _theme_for_email(connection, tenant_id)}
    subject = _check_subject(
        templates.render_text(resolved["subject"], mapping), template_key=template
    )
    body_text = templates.render_text(resolved["body_text"], mapping)[: templates.MAX_BODY_CHARS]
    html_source = resolved["body_html"]
    body_html = (
        templates.render_html(str(html_source), mapping)[: templates.MAX_BODY_CHARS]
        if html_source is not None
        else None
    )

    rows = await insert_many(
        connection,
        NOTIFICATION,
        [
            {
                "user_id": recipient,
                "template": template,
                "subject": subject,
                "body_text": body_text,
                "body_html": body_html,
                "link_entity": entity,
                "link_id": parsed_link_id,
                "link_page": link_page,
                "records": list(records),
                "created_at": NOW,
            }
            for recipient in members
        ],
        tenant_id=tenant_id,
    )
    created: list[dict[str, Any]] = [{"id": row["id"], "user_id": row["user_id"]} for row in rows]

    emails: list[dict[str, Any]] = []
    if CHANNEL_EMAIL in wanted_channels:
        mailed = [
            item
            for item in created
            if not await email_opted_out(connection, tenant_id=tenant_id, user_id=item["user_id"])
        ]
        # Every address in one lookup, not one sidecar call per recipient.
        addresses = await member_emails(
            connection, tenant_id, [UUID(str(item["user_id"])) for item in mailed]
        )
        for item in mailed:
            recipient = item["user_id"]
            address = addresses.get(UUID(str(recipient)))
            if not address or "\r" in address or "\n" in address:
                email_row = await insert(
                    connection,
                    NOTIFICATION_EMAIL,
                    {
                        "notification_id": item["id"],
                        "to_user_id": recipient,
                        "to_email": address or "",
                        "subject": subject,
                        "body_text": body_text,
                        "body_html": body_html,
                        "status": "dead",
                        "records": list(records),
                        "attempts": 0,
                        "last_error": "no email address for this user",
                        "created_at": NOW,
                        "updated_at": NOW,
                    },
                    tenant_id=tenant_id,
                )
                emails.append(
                    {"id": email_row["id"], "user_id": email_row["to_user_id"], "status": "dead"}
                )
                continue
            email_row = await insert(
                connection,
                NOTIFICATION_EMAIL,
                {
                    "notification_id": item["id"],
                    "to_user_id": recipient,
                    "to_email": address,
                    "subject": subject,
                    "body_text": body_text,
                    "body_html": body_html,
                    "status": "queued",
                    "records": list(records),
                    "created_at": NOW,
                    "updated_at": NOW,
                },
                tenant_id=tenant_id,
            )
            await enqueue_email_job(
                connection,
                queue="default",
                handler=NOTIFY_JOB,
                tenant_id=tenant_id,
                payload={"args": [str(email_row["id"])]},
                event_id=email_row["id"],
            )
            emails.append(
                {"id": email_row["id"], "user_id": email_row["to_user_id"], "status": "queued"}
            )

    return NotifyResult(notifications=created, emails=emails)
