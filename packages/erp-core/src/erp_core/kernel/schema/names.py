"""Names of generated constraints and indexes."""

from __future__ import annotations

import hashlib
from typing import Final

__all__ = ["MAX_IDENTIFIER_BYTES", "bounded_identifier"]

#: Longest Postgres identifier in bytes (NAMEDATALEN - 1).
MAX_IDENTIFIER_BYTES: Final[int] = 63


def bounded_identifier(base: str) -> str:
    """``base`` when it fits a Postgres identifier, else a deterministic hash-truncated form."""
    if len(base.encode("utf-8")) <= MAX_IDENTIFIER_BYTES:
        return base
    digest = hashlib.md5(base.encode("utf-8"), usedforsecurity=False).hexdigest()[:7]
    return f"{base[:55]}_{digest}"
