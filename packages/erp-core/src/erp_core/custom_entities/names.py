"""How entities made in the app are called: ``custom.<Name>`` (ADR 0016)."""

from __future__ import annotations

from typing import Final

__all__ = ["NAMESPACE", "is_custom"]

#: What stands where a module's name would. No module can have it.
NAMESPACE: Final = "custom"


def is_custom(entity_key: str) -> bool:
    """Whether ``entity_key`` is an entity a company made, which only that company has."""
    return entity_key.partition(".")[0] == NAMESPACE
