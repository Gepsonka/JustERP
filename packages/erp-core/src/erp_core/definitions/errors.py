"""What goes wrong with a definition, and where it is written."""

from __future__ import annotations

__all__ = ["DefinitionError"]


class DefinitionError(ValueError):
    """A definition that breaks the rules of the model; the message names file, line and field."""
