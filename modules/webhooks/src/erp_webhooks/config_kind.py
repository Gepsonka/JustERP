"""Webhook subscriptions as a configuration kind (issues #106, #224).

Contributed by the optional ``webhooks`` module through the kernel
interface (:mod:`erp_core.config_kinds`): the config engine exports,
plans and applies subscriptions (without secrets) whenever the
``config_as_code`` module is in the build, and simply ignores this kind
otherwise. The kind degrades when this module's own tables are absent
(export is empty, apply fails with an install hint) and it never does
network IO: validation here is syntactic (shape, not DNS), the full SSRF
check runs on the module's API write path and again at delivery time,
and secrets are encrypted with the engine-held key read straight from
the environment.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.config_kinds.canonical import hash_canonical
from erp_core.config_kinds.model import ApplyContext, ConfigKind
from erp_core.config_kinds.safety import SECRET_REF_PREFIX, resolve_secret
from erp_core.db import EngineConnection

__all__ = ["WEBHOOKS_KIND"]

_WEBHOOKS_NOT_INSTALLED = (
    "install the optional 'webhooks' module first"
    " (`erp modules install webhooks` and enable it for the tenant)"
)


def _secret_env_name(subscription_name: str) -> str:
    """Deterministic variable name a webhook export points at."""
    slug = re.sub(r"[^A-Z0-9]+", "_", subscription_name.upper()).strip("_")
    return f"WEBHOOK_SECRET_{slug}" if slug else "WEBHOOK_SECRET_DEFAULT"


async def _export_webhooks(connection: EngineConnection, tenant_id: UUID) -> list[dict[str, Any]]:
    installed = await connection.fetchval("select to_regclass('webhooks.webhook_subscription')")
    if installed is None:
        return []
    rows = await connection.fetch(
        "select name, title, target_url, event_types, active"
        " from webhooks.webhook_subscription where tenant_id = $1 order by name",
        tenant_id,
    )
    return [
        {
            "name": str(row["name"]),
            "title": str(row["title"]),
            "target_url": str(row["target_url"]),
            "event_types": sorted(str(item) for item in (row["event_types"] or [])),
            "active": bool(row["active"]),
            "secret_ref": f"{SECRET_REF_PREFIX}{_secret_env_name(str(row['name']))}",
        }
        for row in rows
    ]


def _fingerprint_webhook(data: Mapping[str, Any]) -> str:
    return hash_canonical(
        {
            "name": data.get("name"),
            "title": data.get("title"),
            "target_url": data.get("target_url"),
            "event_types": sorted(data.get("event_types") or []),
            "active": data.get("active"),
        }
    )


#: Syntactic shape of a subscribable event type (mirrors the module's
#: canonical catalog in `erp_webhooks.catalog`: ``*`` or ``{entity}.{kind}``).
_WEBHOOK_EVENT_TYPE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*\.[A-Za-z][\w.]*$")

#: Upper bound on subscribed event types per subscription (mirrors the
#: module's SSRF guard; the canonical value lives in the module).
_WEBHOOK_MAX_EVENT_TYPES = 50

#: Refuse syntactically absurd URLs before anything else (mirrors the
#: module's SSRF guard).
_WEBHOOK_MAX_URL_LENGTH = 2048


def _validate_webhook_target_url(target_url: str) -> None:
    """Syntactic URL check for config-applied subscriptions (no DNS, no network).

    The module owns the full SSRF validation (resolved-IP range block): it
    runs on the module's API write path and again at delivery time, so an
    unsafe URL stored through config-as-code is still never called. This
    check only rejects malformed URLs early (wrong scheme, credentials,
    absurd length) without importing the module.
    """
    from urllib.parse import urlsplit

    if not target_url or len(target_url) > _WEBHOOK_MAX_URL_LENGTH:
        raise errors.ValidationError(
            f"Invalid target_url: URL must be 1..{_WEBHOOK_MAX_URL_LENGTH} characters",
            field_errors=[{"field": "target_url", "message": "must be a valid URL"}],
        )
    try:
        parts = urlsplit(target_url)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid target_url: {exc}",
            field_errors=[{"field": "target_url", "message": str(exc)}],
        ) from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise errors.ValidationError(
            "Invalid target_url: must be an absolute http(s) URL",
            field_errors=[{"field": "target_url", "message": "must be an absolute http(s) URL"}],
        )
    if parts.username is not None or parts.password is not None:
        raise errors.ValidationError(
            "Invalid target_url: credentials in the URL are never allowed",
            field_errors=[{"field": "target_url", "message": "credentials are never allowed"}],
        )


def _validate_webhook_event_types(event_types: object) -> list[str]:
    """Shape check mirroring the module's canonical catalog (no network)."""
    if not isinstance(event_types, list):
        raise errors.ValidationError(
            "Invalid event_types: must be a list of event type names",
            field_errors=[{"field": "event_types", "message": "must be a list"}],
        )
    if not event_types:
        raise errors.ValidationError(
            "Invalid event_types: must name at least one event type",
            field_errors=[{"field": "event_types", "message": "must not be empty"}],
        )
    if len(event_types) > _WEBHOOK_MAX_EVENT_TYPES:
        raise errors.ValidationError(
            f"Invalid event_types: holds at most {_WEBHOOK_MAX_EVENT_TYPES} entries",
            field_errors=[{"field": "event_types", "message": "too many entries"}],
        )
    normalized: list[str] = []
    for entry in event_types:
        if (
            not isinstance(entry, str)
            or not entry
            or (entry != "*" and _WEBHOOK_EVENT_TYPE_PATTERN.match(entry) is None)
        ):
            raise errors.ValidationError(
                f"Invalid event_types: {entry!r} must be '*' or '{{entity}}.{{kind}}' shaped",
                field_errors=[{"field": "event_types", "message": "must be event type names"}],
            )
        normalized.append(entry)
    if len(set(normalized)) != len(normalized):
        raise errors.ValidationError(
            "Invalid event_types: must not repeat entries",
            field_errors=[{"field": "event_types", "message": "must not repeat entries"}],
        )
    return normalized


def _encrypt_webhook_secret(plaintext: str) -> str:
    """Encrypt a subscription secret with the engine-held key (config apply).

    Same wire format as the module's canonical ``erp_webhooks.secrets``
    (Fernet over ``JUSTERP_WEBHOOK_SECRET_KEY``): the module decrypts
    these rows at delivery time. Kept here so config-as-code never
    imports the optional module.
    """
    from cryptography.fernet import Fernet

    raw = os.environ.get("JUSTERP_WEBHOOK_SECRET_KEY")
    if not raw:
        raise RuntimeError(
            "JUSTERP_WEBHOOK_SECRET_KEY is not set: refusing to handle "
            "subscription secrets without the engine-held key."
        )
    try:
        token: bytes = Fernet(raw.encode("ascii")).encrypt(plaintext.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "JUSTERP_WEBHOOK_SECRET_KEY is not a valid Fernet key "
            "(generate one with `python -c 'from cryptography.fernet import "
            "Fernet; print(Fernet.generate_key().decode())'`)."
        ) from exc
    return token.decode("ascii")


def _validate_webhook_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Shape checks mirroring the subscription endpoints (no network, no secrets)."""
    name = data.get("name")
    if not isinstance(name, str) or not name or len(name) > 200:
        raise errors.ValidationError(
            f"webhook name must be 1..200 characters, got {name!r}",
            field_errors=[{"field": "name", "message": "must be 1..200 characters"}],
        )
    title = data.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        raise errors.ValidationError(
            f"webhook {name!r} title must be 1..200 characters",
            field_errors=[{"field": "title", "message": "must be 1..200 characters"}],
        )
    if not isinstance(data.get("target_url"), str):
        raise errors.ValidationError(
            f"webhook {name!r} target_url must be a string",
            field_errors=[{"field": "target_url", "message": "must be a string"}],
        )
    if type(data.get("active")) is not bool:
        raise errors.ValidationError(
            f"webhook {name!r} active must be true or false",
            field_errors=[{"field": "active", "message": "must be true or false"}],
        )
    try:
        _validate_webhook_target_url(str(data.get("target_url")))
        event_types = _validate_webhook_event_types(data.get("event_types"))
    except errors.ValidationError as exc:
        raise errors.ValidationError(str(exc), field_errors=exc.field_errors) from exc
    return {
        "name": name,
        "title": title.strip(),
        "target_url": str(data.get("target_url")),
        "event_types": sorted(str(item) for item in event_types),
        "active": bool(data.get("active")),
    }


async def _apply_webhook(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    validated = _validate_webhook_data(data)
    name = validated["name"]
    installed = await ctx.connection.fetchval("select to_regclass('webhooks.webhook_subscription')")
    if installed is None:
        raise errors.ValidationError(
            f"webhook {name!r} cannot be applied: {_WEBHOOKS_NOT_INSTALLED}",
            field_errors=[{"field": "name", "message": "webhooks module is not installed"}],
        )
    if action == "delete":
        deleted = await ctx.connection.execute(
            "delete from webhooks.webhook_subscription where tenant_id = $1 and name = $2",
            ctx.tenant_id,
            name,
        )
        if deleted.split()[-1] == "0":
            return "skipped: subscription already absent"
        return "deleted"
    ref = data.get("secret_ref")
    if ref is None:
        raise errors.ValidationError(
            f"webhook {name!r} needs a 'secret_ref' (e.g. 'env:WEBHOOK_SECRET_X');"
            " secrets are never stored in the export",
            field_errors=[{"field": "secret_ref", "message": "a secret reference is required"}],
        )
    row = await ctx.connection.fetchrow(
        "select id from webhooks.webhook_subscription where tenant_id = $1 and name = $2",
        ctx.tenant_id,
        name,
    )
    if row is None:
        # Creates always provision from the target's store: a subscription
        # without a secret cannot sign, so a create without a resolvable
        # reference fails instead of leaving a dead subscription.
        plaintext = resolve_secret(str(ref), ctx.secrets)
        if plaintext is None:
            raise errors.ValidationError(
                f"webhook {name!r} secret reference {ref!r} cannot be resolved"
                " in the target (set the variable or pass an explicit secret)",
                field_errors=[{"field": "secret_ref", "message": "cannot be resolved"}],
            )
        created = await ctx.connection.fetchrow(
            "insert into webhooks.webhook_subscription"
            " (tenant_id, name, title, target_url, event_types, active, created_by)"
            " values ($1, $2, $3, $4, $5, $6, $7) returning id",
            ctx.tenant_id,
            name,
            validated["title"],
            validated["target_url"],
            validated["event_types"],
            validated["active"],
            ctx.actor,
        )
        assert created is not None
        await ctx.connection.execute(
            "insert into webhooks.webhook_secret (subscription_id, tenant_id, secret_cipher)"
            " values ($1, $2, $3) on conflict (subscription_id) do update"
            " set secret_cipher = excluded.secret_cipher, tenant_id = excluded.tenant_id,"
            " rotated_at = now()",
            created["id"],
            ctx.tenant_id,
            _encrypt_webhook_secret(plaintext),
        )
        return "created"
    await ctx.connection.execute(
        "update webhooks.webhook_subscription set title = $1, target_url = $2,"
        " event_types = $3, active = $4, modified_at = now(), version = version + 1"
        " where id = $5 and tenant_id = $6",
        validated["title"],
        validated["target_url"],
        validated["event_types"],
        validated["active"],
        row["id"],
        ctx.tenant_id,
    )
    has_secret = await ctx.connection.fetchval(
        "select exists (select 1 from webhooks.webhook_secret"
        " where subscription_id = $1 and tenant_id = $2)",
        row["id"],
        ctx.tenant_id,
    )
    if not bool(has_secret):
        # Adopt the target store's secret for subscriptions that never had
        # one; an existing secret is never overwritten by an apply.
        plaintext = resolve_secret(str(ref), ctx.secrets)
        if plaintext is None:
            raise errors.ValidationError(
                f"webhook {name!r} has no secret and {ref!r} cannot be resolved",
                field_errors=[{"field": "secret_ref", "message": "cannot be resolved"}],
            )
        await ctx.connection.execute(
            "insert into webhooks.webhook_secret (subscription_id, tenant_id, secret_cipher)"
            " values ($1, $2, $3) on conflict (subscription_id) do update"
            " set secret_cipher = excluded.secret_cipher, tenant_id = excluded.tenant_id,"
            " rotated_at = now()",
            row["id"],
            ctx.tenant_id,
            _encrypt_webhook_secret(plaintext),
        )
        return "updated (secret adopted)"
    return "updated (secret kept)"


#: The ``webhooks`` configuration kind (``webhooks.yaml``): subscriptions
#: without secrets, secret by reference. Registered from
#: :class:`WebhooksModule <erp_webhooks.WebhooksModule>` through
#: :attr:`Module.config_kinds
#: <erp_core.modules.registration.Module.config_kinds>`.
WEBHOOKS_KIND: Final = ConfigKind(
    name="webhooks",
    file="webhooks.yaml",
    export=_export_webhooks,
    identifier=lambda data: str(data.get("name")),
    fingerprint=_fingerprint_webhook,
    apply_item=_apply_webhook,
)
