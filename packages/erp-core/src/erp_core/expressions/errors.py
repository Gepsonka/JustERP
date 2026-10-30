"""Typed errors for the safe expression language (``schemas/expressions/GRAMMAR.md``).

Both errors subclass :class:`erp_core.errors.ValidationError`, so the API maps
them to HTTP 400 with the existing problem-details shape. Every error carries
the character ``position`` where it was detected (``len(expression)`` for
unexpected end of input, ``0`` for an over-length expression, ``None`` only
when evaluation fails before any node runs, e.g. a malformed context root).
"""

from __future__ import annotations

from erp_core.errors import ValidationError


class ExpressionError(ValidationError):
    """Base class for expression failures; carries the source offset."""

    def __init__(self, message: str, *, position: int | None) -> None:
        super().__init__(message)
        self.position = position


class ExpressionSyntaxError(ExpressionError):
    """The expression is too long, too deep, or not in the §2 grammar."""


class ExpressionEvalError(ExpressionError):
    """A well-formed expression that cannot be evaluated in this context."""
