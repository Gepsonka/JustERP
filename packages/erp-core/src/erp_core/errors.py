"""Typed domain errors (mapped to HTTP by exception handlers)."""


class DomainError(Exception):
    def __init__(self, message: str, path: str | None = None) -> None:
        super().__init__(message)
        self.path = path


class ValidationError(DomainError):
    pass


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
