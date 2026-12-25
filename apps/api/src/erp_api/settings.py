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

    rate_limit_enabled: bool = Field(default=True, validation_alias="RATE_LIMIT_ENABLED")
    rate_limit_max_requests: int = Field(default=1000, validation_alias="RATE_LIMIT_MAX_REQUESTS")
    rate_limit_window_seconds: float = Field(
        default=60.0, validation_alias="RATE_LIMIT_WINDOW_SECONDS"
    )
    rate_limit_tenant_max_requests: int = Field(
        default=5000, validation_alias="RATE_LIMIT_TENANT_MAX_REQUESTS"
    )
    rate_limit_tenant_window_seconds: float = Field(
        default=60.0, validation_alias="RATE_LIMIT_TENANT_WINDOW_SECONDS"
    )
    # Best-effort flood guard for deployments where clients reach the API
    # directly. OFF by default (0 = disabled): behind a reverse
    # proxy/ingress every client appears as the proxy address and would
    # share one bucket, so only enable it with no proxy in front. Trusting
    # X-Forwarded-For is deliberately not implemented (no trusted-proxy
    # configuration exists); per-user and per-tenant limits after
    # authentication are the supported protection.
    rate_limit_ip_max_requests: int = Field(
        default=0, validation_alias="RATE_LIMIT_IP_MAX_REQUESTS"
    )
    rate_limit_ip_window_seconds: float = Field(
        default=60.0, validation_alias="RATE_LIMIT_IP_WINDOW_SECONDS"
    )
    # Concurrent realtime SSE streams (``ARCHITECTURE.md`` §17.3): one tab
    # opens one stream, but tabs, devices and automation add up, and every
    # open stream holds a queue the shared listener fans out to. Past the
    # per-user or per-tenant cap the subscribe fails with 429 problem+json
    # (``Retry-After`` + ``RateLimit-*`` headers, like the rate limiter).
    rate_limit_streams_per_user: int = Field(
        default=10, validation_alias="RATE_LIMIT_STREAMS_PER_USER"
    )
    rate_limit_streams_per_tenant: int = Field(
        default=100, validation_alias="RATE_LIMIT_STREAMS_PER_TENANT"
    )
    # Global-decorator orphan check (issue #192): modules must register
    # hooks/controllers from ``Module.register`` (``ctx.hooks.register`` /
    # ``ctx.controllers``); the global ``@hook`` / ``@controller`` /
    # ``@extends`` decorators are for tests and examples only. Off by
    # default the engine logs one WARNING per decorated function or class
    # that never reached the frozen registries; True turns it into a
    # startup error instead.
    strict_global_decorators: bool = Field(
        default=False, validation_alias="STRICT_GLOBAL_DECORATORS"
    )

    # Engine-internal listener (issue #362): the token-claims endpoint the
    # sign-in service calls, served on its own address, never on the public
    # port. Unset port: no internal listener (the sign-in service then
    # cannot mint access tokens). Never publish or route this port.
    engine_internal_host: str = Field(default="127.0.0.1", validation_alias="ENGINE_INTERNAL_HOST")
    engine_internal_port: int | None = Field(
        default=None, ge=0, le=65535, validation_alias="ENGINE_INTERNAL_PORT"
    )

    def cors_origins(self) -> list[str]:
        """Parsed allowlist: split on commas, drop blanks."""
        return [part.strip() for part in self.cors_allow_origins.split(",") if part.strip()]
