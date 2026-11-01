"""Write-path validation for notification templates (issue #54).

Registered by ``NotificationsModule`` on ``notifications.NotificationTemplate``: every
create and update re-validates the template key, the renderable
subject/body and the channel list, so the generic resource API enforces
the same policy as ``ctx.notify``. Sizes are capped so one tenant
cannot bloat the table with a megabyte template.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

from erp_core import errors

from erp_notifications import templates
from erp_notifications.service import CHANNEL_EMAIL, CHANNEL_IN_APP

__all__ = [
    "TEMPLATE_ENTITY",
    "after_template_stored",
    "before_template_stored",
    "validate_template",
    "validate_template_doc",
]

#: Entity the hooks below attach to.
TEMPLATE_ENTITY: Final[str] = "notifications.NotificationTemplate"

#: Template keys are the ``template=`` reference in hooks and workflows.
_KEY_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]*$")

_MAX_KEY_CHARS: Final[int] = 100
_MAX_LINK_ENTITY_CHARS: Final[int] = 200


def validate_template_doc(doc: Mapping[str, Any]) -> None:
    """Validate a template document; raises :exc:`ValidationError`.

    Only fields present in ``doc`` are checked, so partial updates work:
    a PATCH without ``subject`` keeps the stored subject.
    """
    if "template_key" in doc and doc["template_key"] is not None:
        key = str(doc["template_key"])
        if _KEY_PATTERN.match(key) is None or len(key) > _MAX_KEY_CHARS:
            raise errors.ValidationError(
                f"Invalid template_key: {key!r} must be lowercase alphanumeric/underscore",
                field_errors=[
                    {
                        "field": "template_key",
                        "message": "must be lowercase alphanumeric/underscore, max 100 chars",
                    }
                ],
            )
    if "subject" in doc and doc["subject"] is not None:
        subject = str(doc["subject"])
        if not subject.strip() or len(subject) > templates.MAX_SUBJECT_CHARS:
            raise errors.ValidationError(
                "Invalid subject: must be 1-500 characters",
                field_errors=[{"field": "subject", "message": "must be 1-500 characters"}],
            )
        if "\r" in subject or "\n" in subject:
            raise errors.ValidationError(
                "Invalid subject: must not contain newlines",
                field_errors=[{"field": "subject", "message": "must not contain newlines"}],
            )
    for field in ("body_text", "body_html"):
        if field in doc and doc[field] is not None:
            body = str(doc[field])
            if field == "body_text" and not body.strip():
                raise errors.ValidationError(
                    "Invalid body_text: must not be blank",
                    field_errors=[{"field": "body_text", "message": "must not be blank"}],
                )
            if len(body) > templates.MAX_BODY_CHARS:
                raise errors.ValidationError(
                    f"Invalid {field}: must be at most {templates.MAX_BODY_CHARS} characters",
                    field_errors=[
                        {
                            "field": field,
                            "message": f"must be at most {templates.MAX_BODY_CHARS} characters",
                        }
                    ],
                )
    if "channels" in doc and doc["channels"] is not None:
        raw = doc["channels"]
        values = list(raw) if isinstance(raw, (list, tuple)) else [raw]
        allowed = {CHANNEL_IN_APP, CHANNEL_EMAIL}
        if not values or any(str(item) not in allowed for item in values):
            raise errors.ValidationError(
                "Invalid channels: must be 'in_app' and/or 'email'",
                field_errors=[{"field": "channels", "message": "must be 'in_app' and/or 'email'"}],
            )
    if "link_entity" in doc and doc["link_entity"] is not None:
        entity = str(doc["link_entity"])
        if not entity.strip() or len(entity) > _MAX_LINK_ENTITY_CHARS:
            raise errors.ValidationError(
                "Invalid link_entity: must be 1-200 characters",
                field_errors=[{"field": "link_entity", "message": "must be 1-200 characters"}],
            )


async def validate_template(doc: dict[str, Any], ctx: Any) -> None:
    """Hook entry point for the ``validate`` event (ignores ``ctx``)."""
    del ctx
    validate_template_doc(doc)


async def before_template_stored(doc: dict[str, Any], ctx: Any) -> None:
    """Hook entry point for ``before_insert``/``before_update``.

    The generic write path JSON-encodes every list (``_bind_value``),
    which the ``text[]`` column rejects, so the validated list is
    handed over as a tuple — asyncpg binds tuples as Postgres arrays
    natively, while ``_bind_value`` passes them through untouched.
    """
    del ctx
    channels = doc.get("channels")
    if isinstance(channels, list):
        doc["channels"] = tuple(str(item) for item in channels)


async def after_template_stored(doc: dict[str, Any], ctx: Any) -> None:
    """Hook entry point for ``after_insert``/``after_update``.

    Restores the tuple handed to the database back to a list, so hook
    side effects (outbox payloads, audit) stay clean.
    """
    del ctx
    channels = doc.get("channels")
    if isinstance(channels, tuple):
        doc["channels"] = list(channels)
