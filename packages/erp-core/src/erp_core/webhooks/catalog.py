"""Event-type catalog for webhook subscriptions (issue #55).

The admin UI offers the event types the outbox really emits: the
standard document lifecycle per installed entity
(``{entity}.created/.updated/.submitted/.cancelled/.deleted``). Custom
events (``ctx.emit``) have no document and are subscribed by exact name.
"""

from __future__ import annotations

import re
from typing import Final

from erp_core.outbox import STANDARD_EVENT_KINDS
from erp_core.webhooks.ssrf import MAX_EVENT_TYPES

__all__ = [
    "EVENT_TYPE_PATTERN",
    "MAX_EVENT_TYPES",
    "standard_event_types",
    "validate_event_types",
]

#: Shape of a subscribable event type: ``*`` (everything) or
#: ``{entity}.{kind...}`` with dotted suffixes (``.workflow.{state}``).
EVENT_TYPE_PATTERN: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_]*\.[A-Za-z][\w.]*$")


def standard_event_types(entity_keys: list[str]) -> list[str]:
    """Standard lifecycle types for ``entity_keys`` (sorted, deduplicated)."""
    seen: set[str] = set()
    for key in sorted(set(entity_keys)):
        if not key:
            continue
        for kind in STANDARD_EVENT_KINDS:
            seen.add(f"{key}.{kind}")
    return sorted(seen)


def validate_event_types(event_types: object) -> list[str]:
    """Validate a subscription's event-type list; returns normalized entries.

    Raises :exc:`ValueError` for non-lists, empty lists, oversized lists,
    or entries that are neither ``*`` nor ``{entity}.{kind}`` shaped.
    Unknown-but-shaped names pass (custom ``ctx.emit`` events have no
    catalog); a typo simply never fires, and the test-send endpoint lets
    the admin prove the subscription works.
    """
    if not isinstance(event_types, list):
        raise ValueError("event_types must be a list of event type names")
    if not event_types:
        raise ValueError("event_types must name at least one event type")
    if len(event_types) > MAX_EVENT_TYPES:
        raise ValueError(f"event_types holds at most {MAX_EVENT_TYPES} entries")
    normalized: list[str] = []
    for entry in event_types:
        if not isinstance(entry, str) or not entry:
            raise ValueError("event_types entries must be non-empty strings")
        if entry != "*" and EVENT_TYPE_PATTERN.match(entry) is None:
            raise ValueError(f"event type {entry!r} must be '*' or '{'{entity}.{kind}'}' shaped")
        normalized.append(entry)
    if len(set(normalized)) != len(normalized):
        raise ValueError("event_types must not repeat entries")
    return normalized
