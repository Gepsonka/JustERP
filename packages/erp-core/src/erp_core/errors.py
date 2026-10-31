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


class UnprocessableError(ValidationError):
    """A syntactically valid request the API refuses to apply; HTTP 422.

    Shares the ``validation_error`` problem shape with :class:`ValidationError`
    but keeps its status code: 400 is a semantic rejection (bad field value),
    422 is a request-shape rejection (FastAPI body errors, an idempotency key
    reused with a different body). Carries ``field_errors`` the same way.
    """


class PermissionDenied(DomainError):
    pass


class NotFound(DomainError):
    pass


class ConflictError(DomainError):
    """A request conflicts with current state; the API maps this to HTTP 409.

    ``field_errors`` carries per-field problems (``{"field", "code",
    "message"}``) for unique violations the API can attribute to one
    field, so the API can return the ``{"type", "title", "errors",
    "details"}`` envelope; version conflicts carry no field errors and
    surface ``details.current_version`` instead.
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


class ImmutableDocument(ConflictError):
    pass


class InvitationsUnsafeError(ConflictError):
    """Invitation work refused: the Auth configuration is unsafe (issue #215).

    A verified JWT email proves the token signature, not that the address
    belongs to the holder: with open sign-up and email auto-confirm anyone
    can hold any address. Invitations only proceed when sign-up is disabled
    or email auto-confirm is off. The API maps this to HTTP 409 with the
    ``invitations_unsafe_auth_configuration`` problem type.
    """


class IntegrationError(DomainError):
    pass
