"""Typed domain errors (mapped to HTTP by exception handlers)."""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    def __init__(self, message: str, path: str | None = None) -> None:
        super().__init__(message)
        self.path = path
        self.details: dict[str, Any] = {}


class ValidationError(DomainError):
    """A request the engine refuses to accept; the API maps this to HTTP 400.

    ``field_errors`` carries per-field problems (``{"field", "message"}``)
    so the API can return the ``{"type", "title", "errors"}`` envelope
    without leaking internals. ``str(exc)`` stays a safe one-line summary.
    """

    def __init__(
        self,
        message: str,
        path: str | None = None,
        *,
        field_errors: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message, path)
        self.field_errors: list[dict[str, str]] = list(field_errors or [])


class PermissionDenied(DomainError):
    pass


class NotFound(DomainError):
    pass


class ConflictError(DomainError):
    pass


class ImmutableDocument(ConflictError):
    pass


class IntegrationError(DomainError):
    pass
