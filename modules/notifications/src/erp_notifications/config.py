"""SMTP settings for the notification email channel (issue #54).

All values come from the environment (``ARCHITECTURE.md`` §23: secrets
never live in metadata); names match ``.env.example``. The worker and
any process sending mail share this object.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Final

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = [
    "SETTINGS_ENV_PREFIX",
    "SmtpSettings",
    "get_smtp_settings",
]

#: Environment prefix for every SMTP setting (``.env.example``).
SETTINGS_ENV_PREFIX: Final[str] = "JUSTERP_SMTP_"


class SmtpSettings(BaseSettings):
    """Engine-held SMTP configuration for notification email."""

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix=SETTINGS_ENV_PREFIX)

    host: str = Field(
        default="127.0.0.1",
        validation_alias="HOST",
        description="SMTP relay hostname.",
    )
    port: int = Field(
        default=25,
        ge=1,
        le=65535,
        validation_alias="PORT",
        description="SMTP relay port.",
    )
    username: str = Field(
        default="",
        validation_alias="USERNAME",
        description="SMTP auth username (empty means no authentication).",
    )
    password: SecretStr | None = Field(
        default=None,
        validation_alias="PASSWORD",
        description="SMTP auth password (empty means no authentication).",
    )
    use_starttls: bool = Field(
        default=True,
        validation_alias="USE_STARTTLS",
        description="Upgrade with STARTTLS before authenticating.",
    )
    from_address: str = Field(
        default="justerp@localhost",
        validation_alias="FROM",
        description="Envelope and From: address for notification mail.",
    )
    timeout_seconds: float = Field(
        default=30.0,
        ge=1.0,
        le=300.0,
        validation_alias="TIMEOUT_SECONDS",
        description="Socket timeout per SMTP operation.",
    )


@lru_cache(maxsize=1)
def get_smtp_settings() -> SmtpSettings:
    """Process-wide SMTP settings (tests set env vars, then clear this)."""
    return SmtpSettings()
