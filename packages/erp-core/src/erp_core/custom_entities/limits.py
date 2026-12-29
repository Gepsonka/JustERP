"""How much a company can define (ADR 0016).

Every process keeps the definitions it works with, compiled, so what one company
defines costs all others memory. Operators can change the limits for their
installation; the docs name them (Self-hosting).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

__all__ = ["DefinitionLimits"]

_ENTITIES: Final = 200
_CHARACTERS: Final = 200_000
_CHOICES: Final = 500


@dataclass(frozen=True, slots=True)
class DefinitionLimits:
    """The limits of this installation."""

    #: Entities of one company, drafts included.
    entities: int = _ENTITIES
    #: Characters of one definition with its permissions, as JSON.
    characters: int = _CHARACTERS
    #: Choices of one field.
    choices: int = _CHOICES

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> DefinitionLimits:
        """What ``CUSTOM_ENTITY_MAX_*`` say; a value that is no positive number counts as unset."""
        given = os.environ if env is None else env
        return cls(
            entities=_env_number("CUSTOM_ENTITY_MAX_COUNT", _ENTITIES, given),
            characters=_env_number("CUSTOM_ENTITY_MAX_CHARACTERS", _CHARACTERS, given),
            choices=_env_number("CUSTOM_ENTITY_MAX_CHOICES", _CHOICES, given),
        )


def _env_number(name: str, default: int, env: Mapping[str, str]) -> int:
    text = env.get(name, "").strip()
    return int(text) if text.isdecimal() and int(text) > 0 else default
