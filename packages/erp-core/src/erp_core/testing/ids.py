"""The other ways to write one id (issue #501)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final
from uuid import UUID

__all__ = ["ID_SPELLINGS"]

#: Every way a person, a spreadsheet or another program may write an id that
#: the API answers in lower case with dashes.
ID_SPELLINGS: Final[Mapping[str, Callable[[str], str]]] = {
    "capitals": str.upper,
    "braces": lambda value: f"{{{value}}}",
    "no-dashes": lambda value: UUID(value).hex,
    "spaces-around": lambda value: f"  {value}\n",
}
