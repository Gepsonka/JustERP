"""Canonicalization and hashing for configuration comparison (§7.5).

Mirrors ``tools/ci/upgrade_snapshot.py`` (same volatile keys, same
sorted-key JSON): the acceptance check for issue #106 compares the
compiled metadata of every entity between two tenants, and the export
stores that hash in ``config.yaml``. The copy lives here instead of an
import because the CI tool is not an installed package; when one changes,
change the other (both docstrings point at each other).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, Final

__all__ = ["VOLATILE_KEYS", "canonicalize", "hash_canonical"]

#: Keys that never count as a configuration change (timestamps, ids,
#: versions, ETags). Same set as ``tools/ci/upgrade_snapshot.py``.
VOLATILE_KEYS: Final = frozenset(
    {
        "id",
        "created_at",
        "updated_at",
        "applied_at",
        "orphaned_at",
        "metadata_version",
        "etag",
        "version",
    }
)


def canonicalize(document: Any) -> Any:
    """Strip volatile keys recursively and sort mappings for stable JSON."""
    if isinstance(document, Mapping):
        return {
            key: canonicalize(value)
            for key, value in sorted(document.items())
            if key not in VOLATILE_KEYS
        }
    if isinstance(document, list):
        return [canonicalize(item) for item in document]
    return document


def hash_canonical(document: Any) -> str:
    """SHA-256 over the canonical JSON of ``document`` (hex)."""
    canonical = canonicalize(document)
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()
