"""API settings (``ARCHITECTURE.md`` §6, `skills/FASTAPI.md`).

Deployments serving the web app and the API on different origins set
``CORS_ALLOW_ORIGINS`` to a comma-separated allowlist; it stays empty by
default so same-origin deployments send no CORS headers at all.
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ApiSettings(BaseSettings):
    """API settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True)

    cors_allow_origins: str = Field(default="", validation_alias="CORS_ALLOW_ORIGINS")

    def cors_origins(self) -> list[str]:
        """Parsed allowlist: split on commas, drop blanks."""
        return [part.strip() for part in self.cors_allow_origins.split(",") if part.strip()]
