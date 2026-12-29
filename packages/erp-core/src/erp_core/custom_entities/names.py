"""How entities made in the app are called: ``custom.<Name>`` (ADR 0016)."""

from __future__ import annotations

import re
from typing import Final

__all__ = ["BUILDER", "ENTITY_NAME", "NAMESPACE", "is_custom", "key_of"]

#: What stands where a module's name would. No module can have it.
NAMESPACE: Final = "custom"

#: Stands for the right to make entities wherever rights are asked for. No entity
#: is called this, because their names start with a capital letter.
BUILDER: Final = f"{NAMESPACE}.entities"

#: The name of an entity, without the namespace.
ENTITY_NAME: Final = re.compile(r"[A-Z][A-Za-z0-9]{0,62}")


def is_custom(entity_key: str) -> bool:
    """Whether ``entity_key`` is an entity a company made, which only that company has."""
    return entity_key.partition(".")[0] == NAMESPACE


def key_of(name: str) -> str:
    """The key of the entity ``name``."""
    return f"{NAMESPACE}.{name}"
