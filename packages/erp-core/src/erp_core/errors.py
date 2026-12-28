"""Typed domain errors (mapped to HTTP by exception handlers)."""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """Base error with an optional stable localization code (issue #254).

    ``code`` names a catalog template (``error.code.<code>``, or a
    module-namespaced key such as ``tax_hu.error.unknown_category``) the
    API uses to localize ``detail`` and per-field messages; ``params``
    feeds the template (``entity``, ``right``, ``field``, ...). ``str(exc)``
    stays the English source text either way.
    """

    def __init__(
        self,
        message: str,
        path: str | None = None,
        *,
        code: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.path = path
        self.code = code
        self.params: dict[str, Any] = dict(params or {})
        self.details: dict[str, Any] = {}


class ValidationError(DomainError):
    """A request the engine refuses to accept; the API maps this to HTTP 400.

    ``field_errors`` carries per-field problems (``{"field", "message"}``
    plus an optional stable ``code``) so the API can return the
    ``{"type", "title", "errors"}`` envelope without leaking internals.
    ``str(exc)`` stays a safe one-line summary.
    """

    def __init__(
        self,
        message: str,
        path: str | None = None,
        *,
        field_errors: list[dict[str, str]] | None = None,
        code: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, path, code=code, params=params)
        self.field_errors: list[dict[str, str]] = list(field_errors or [])


class UnprocessableError(ValidationError):
    """A syntactically valid request the API refuses to apply; HTTP 422.

    Shares the ``validation_error`` problem shape with :class:`ValidationError`
    but keeps its status code: 400 is a semantic rejection (bad field value),
    422 is a request-shape rejection (FastAPI body errors, an idempotency key
    reused with a different body). Carries ``field_errors`` the same way.
    """


class PermissionDenied(DomainError):
    """The caller lacks the permission for this action."""


class TenantSuspendedError(PermissionDenied):
    """The tenant is suspended: nobody works in it until it is reopened.

    The API answers 403 with the problem type ``tenant_suspended``, which tells
    a client to explain it instead of signing the person out. The operator
    suspends and reopens a tenant with ``erp tenant suspend`` and ``resume``.
    """

    def __init__(self) -> None:
        super().__init__("This company is suspended.", code="tenant_suspended")


class NotFound(DomainError):
    """The document or resource does not exist for this tenant."""


class AnswerGone(DomainError):
    """A repeated request went through before, but its answer is no longer kept; HTTP 410.

    Nothing was carried out this time. ``records`` in ``details`` names what
    the answer held (``{"entity", "id"}``), so the caller can go there.
    """

    def __init__(self, message: str, *, records: list[dict[str, str]]) -> None:
        super().__init__(message, code="answer_gone")
        self.details["records"] = records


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
        code: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        DomainError.__init__(self, message, path, code=code, params=params)
        self.field_errors: list[dict[str, str]] = list(field_errors or [])


class ImmutableDocument(ConflictError):
    """The document is submitted or cancelled and cannot change."""


class InvitationsUnsafeError(ConflictError):
    """Invitation work refused: the Auth configuration is unsafe (issue #215).

    A verified JWT email proves the token signature, not that the address
    belongs to the holder: with open sign-up and email auto-confirm anyone
    can hold any address. Invitations only proceed when sign-up is disabled
    or email auto-confirm is off. The API maps this to HTTP 409 with the
    ``invitations_unsafe_auth_configuration`` problem type.
    """


class IntegrationError(DomainError):
    """An external system the request depends on failed."""


class FeatureUnavailable(DomainError):
    """A code path needs a feature whose provider is absent (``ARCHITECTURE.md`` §9.12).

    Raised only when the caller's ``uses`` fallback is ``error``: that code
    path cannot work without the feature. The API maps this to HTTP 503
    ``feature_unavailable`` problem+json so callers can distinguish "the
    deployment lacks this capability" from a bug. Carries the feature id,
    the absent provider (if any module in the build offers it), and why it
    is unavailable in ``details``.
    """

    def __init__(
        self,
        message: str,
        path: str | None = None,
        *,
        feature: str,
        provider: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message, path)
        self.details["feature"] = feature
        if provider is not None:
            self.details["provider"] = provider
        if reason is not None:
            self.details["reason"] = reason


class ServiceUnavailable(DomainError):
    """A service the request needs does not answer right now; HTTP 503.

    Nothing was carried out, and the same request can work after
    ``retry_after`` seconds. A missing feature is :class:`FeatureUnavailable`.
    """

    def __init__(
        self,
        message: str,
        path: str | None = None,
        *,
        retry_after: int,
        code: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, path, code=code, params=params)
        self.retry_after = retry_after
