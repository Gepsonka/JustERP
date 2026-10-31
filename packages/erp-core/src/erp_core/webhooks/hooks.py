"""Write-path validation for webhook subscriptions (issue #55).

Registered by ``CoreModule`` on ``core.WebhookSubscription``: every
create and update re-validates the target URL (SSRF creation rules) and
the event-type list, so the generic resource API enforces the same
policy as the custom endpoints. Secrets are never part of the document
— the entity carries no secret field — so there is nothing to strip.
"""

from __future__ import annotations

from typing import Any

from erp_core import errors
from erp_core.webhooks.catalog import validate_event_types
from erp_core.webhooks.config import get_webhook_settings
from erp_core.webhooks.service import SUBSCRIPTION_ENTITY
from erp_core.webhooks.ssrf import SSRFError, normalize_allowed_hosts, validate_target_url

__all__ = [
    "SUBSCRIPTION_ENTITY",
    "after_subscription_stored",
    "before_subscription_stored",
    "validate_subscription_doc",
]


def validate_subscription_doc(doc: dict[str, Any]) -> None:
    """Validate a subscription document; raises :exc:`ValidationError`.

    Only fields present in ``doc`` are checked, so partial updates work:
    a PATCH without ``target_url`` keeps the stored URL.
    """
    settings = get_webhook_settings()
    allowed = normalize_allowed_hosts(settings.allow_hosts or None)
    if "target_url" in doc and doc["target_url"] is not None:
        try:
            validate_target_url(
                str(doc["target_url"]),
                allow_http=settings.allow_http,
                allowed_hosts=allowed,
            )
        except (SSRFError, ValueError) as exc:
            raise errors.ValidationError(
                f"Invalid target_url: {exc}",
                field_errors=[{"field": "target_url", "message": str(exc)}],
            ) from exc
    if "event_types" in doc and doc["event_types"] is not None:
        try:
            validate_event_types(doc["event_types"])
        except ValueError as exc:
            raise errors.ValidationError(
                f"Invalid event_types: {exc}",
                field_errors=[{"field": "event_types", "message": str(exc)}],
            ) from exc


async def validate_subscription(doc: dict[str, Any], ctx: Any) -> None:
    """Hook entry point for the ``validate`` event (ignores ``ctx``)."""
    del ctx
    validate_subscription_doc(doc)


async def before_subscription_stored(doc: dict[str, Any], ctx: Any) -> None:
    """Hook entry point for ``before_insert``/``before_update``.

    The generic write path JSON-encodes every list (``_bind_value``),
    which the ``text[]`` column rejects, so the validated list is
    handed over as a tuple — asyncpg binds tuples as Postgres arrays
    natively, while ``_bind_value`` passes them through untouched.
    Responses are fresh reads (native lists), and
    ``after_subscription_stored`` restores the list so hook side
    effects (outbox payloads, audit) stay clean.
    """
    del ctx
    event_types = doc.get("event_types")
    if isinstance(event_types, list):
        doc["event_types"] = tuple(str(item) for item in event_types)


async def after_subscription_stored(doc: dict[str, Any], ctx: Any) -> None:
    """Hook entry point for ``after_insert``/``after_update``."""
    del ctx
    event_types = doc.get("event_types")
    if isinstance(event_types, tuple):
        doc["event_types"] = [str(item) for item in event_types]
