"""Transactional outbox emit side (ARCHITECTURE.md §13.1, §13.2).

Every document change writes an event row **in the same transaction**, so
events are never sent for rolled-back changes and never lost on crash. The
worker dispatcher (:mod:`erp_worker.dispatcher`) moves pending rows into
the queue transport afterwards.

Standard event types are ``{entity}.created``, ``.updated``, ``.submitted``,
``.cancelled``, ``.deleted`` and ``.workflow.{state}``; modules emit custom
events (``ctx.emit``) through the same :func:`emit_event` path with
``entity_key`` left empty.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

from erp_core.data.writes import Table, insert

if TYPE_CHECKING:
    from erp_core.db import EngineConnection

__all__ = [
    "STANDARD_EVENT_KINDS",
    "DocumentEventKind",
    "emit_event",
    "event_type",
    "is_standard_event_type",
    "workflow_event_type",
]

#: Lifecycle suffixes of standard document events (§13.2).
DocumentEventKind = Literal["created", "updated", "submitted", "cancelled", "deleted"]

STANDARD_EVENT_KINDS: Final[tuple[str, ...]] = (
    "created",
    "updated",
    "submitted",
    "cancelled",
    "deleted",
)

#: Infix marking workflow state events: ``{entity}.workflow.{state}``.
WORKFLOW_INFIX: Final[str] = ".workflow."


def event_type(entity_key: str, kind: DocumentEventKind | str) -> str:
    """Build a standard document event type (``{entity}.{kind}``)."""
    if not entity_key:
        raise ValueError("entity_key must not be blank")
    if not kind:
        raise ValueError("kind must not be blank")
    return f"{entity_key}.{kind}"


def workflow_event_type(entity_key: str, state: str) -> str:
    """Build a workflow state event type (``{entity}.workflow.{state}``)."""
    if not entity_key:
        raise ValueError("entity_key must not be blank")
    if not state:
        raise ValueError("state must not be blank")
    return f"{entity_key}.workflow.{state}"


def is_standard_event_type(event_type_value: str) -> bool:
    """Whether ``event_type_value`` is a standard document event (§13.2).

    Custom events (``ctx.emit``) return ``False``. Used by the dispatcher
    to route standard events to the ``events`` queue.
    """
    if WORKFLOW_INFIX in event_type_value:
        return True
    return event_type_value.rpartition(".")[2] in STANDARD_EVENT_KINDS


OUTBOX: Final = Table(
    "events.outbox", columns=("event_type", "entity_key", "document_id", "payload")
)


async def emit_event(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    event_type: str,
    payload: Mapping[str, Any] | None = None,
    entity_key: str | None = None,
    document_id: UUID | None = None,
) -> UUID:
    """Insert one outbox row inside the caller's transaction (§13.1).

    Never commits: the row becomes visible to the dispatcher only when the
    caller's transaction commits, and a rollback discards it. Returns the
    new row id, which is the ``event_id`` consumers use for idempotency.
    """
    if not event_type:
        raise ValueError("event_type must not be blank")
    row = await insert(
        connection,
        OUTBOX,
        {
            "event_type": event_type,
            "entity_key": entity_key,
            "document_id": document_id,
            "payload": _payload_json(payload),
        },
        tenant_id=tenant_id,
    )
    row_id = row["id"]
    if not isinstance(row_id, UUID):
        raise TypeError(f"outbox insert returned {type(row_id).__name__}, expected UUID")
    return row_id


def _payload_json(payload: Mapping[str, Any] | None) -> str:
    """Serialize the payload; ``None`` becomes an empty object."""
    return json.dumps(dict(payload) if payload is not None else {})
