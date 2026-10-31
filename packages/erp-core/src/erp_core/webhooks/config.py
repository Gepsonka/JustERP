"""Webhook settings (issue #55).

One engine-held settings object used by both the API and the worker, so
signing, SSRF and retention behave identically on every process. All
values come from the environment (``ARCHITECTURE.md`` §23: secrets never
live in metadata); names match ``.env.example``.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Final

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = [
    "SETTINGS_ENV_PREFIX",
    "WebhookSettings",
    "get_webhook_settings",
]

#: Environment prefix for every webhook setting (``.env.example``).
SETTINGS_ENV_PREFIX: Final[str] = "JUSTERP_WEBHOOK_"


class WebhookSettings(BaseSettings):
    """Engine-held webhook configuration.

    ``secret_key`` encrypts subscription secrets at rest (Fernet,
    ``cryptography``); it is required in every process that provisions
    secrets or signs deliveries and fails closed when unset. ``allow_http``
    and ``allow_hosts`` are development-only relaxations of the SSRF
    guard — never enable them in production.
    """

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix=SETTINGS_ENV_PREFIX)

    secret_key: SecretStr | None = Field(
        default=None,
        validation_alias="SECRET_KEY",
        description="Base64 Fernet key encrypting subscription secrets at rest.",
    )
    allow_http: bool = Field(
        default=False,
        validation_alias="ALLOW_HTTP",
        description="Development only: permit plain-http targets and loopback.",
    )
    allow_hosts: str = Field(
        default="",
        validation_alias="ALLOW_HOSTS",
        description="Development only: comma-separated hostnames or IP/CIDRs "
        "exempt from the SSRF private-range block.",
    )
    delivery_log_retention_days: int = Field(
        default=90,
        ge=1,
        le=3650,
        validation_alias="DELIVERY_LOG_RETENTION_DAYS",
        description="Completed delivery rows older than this are pruned.",
    )


@lru_cache(maxsize=1)
def get_webhook_settings() -> WebhookSettings:
    """Process-wide webhook settings (tests set env vars, then clear this)."""
    return WebhookSettings()
