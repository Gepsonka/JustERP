"""Realtime hint publisher fed by the outbox dispatcher (``ARCHITECTURE.md`` §17.3).

Live updates are **invalidation hints, not data**: when the dispatcher
moves an outbox row for an entity event (``created``, ``updated``,
``submitted``, ``cancelled``, ``deleted``) it also runs
``pg_notify('realtime_hints', ...)`` with
``{tenant_id, entity, id, version, event}`` in the **same transaction** as
the move, so a hint is never sent for a rolled-back change. The API fans
the channel out to SSE subscribers (``apps/api/src/erp_api/realtime.py``),
which refetch through the API — the hint itself carries no field values.

A failed notify must never block the outbox: every failure is logged and
swallowed, and the dispatch still marks the row dispatched.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Final
from uuid import UUID

logger = logging.getLogger(__name__)

#: Postgres channel the dispatcher notifies per entity event (§17.3).
REALTIME_CHANNEL: Final[str] = "realtime_hints"

#: Outbox suffixes that produce a hint. Workflow state events
#: (``{entity}.workflow.{state}``) ride the queues but stay silent on the
#: live channel: the accompanying ``submitted``/``cancelled`` row already
#: invalidates the same views.
REALTIME_EVENT_KINDS: Final[tuple[str, ...]] = (
    "created",
    "updated",
    "submitted",
    "cancelled",
    "deleted",
)


def hint_event_kind(event_type: str) -> str | None:
    """Return the realtime kind for ``event_type``, or ``None`` to skip.

    Only the five document lifecycle suffixes produce hints; custom events
    (``ctx.emit`` without an entity suffix), workflow transitions and rows
    without an entity target return ``None``.
    """
    if not isinstance(event_type, str) or not event_type:
        return None
    kind = event_type.rpartition(".")[2]
    return kind if kind in REALTIME_EVENT_KINDS else None


def _coerce_version(payload: Any) -> int:
    """Extract a positive integer version from an outbox payload.

    Payloads carry ``version`` at the top level when the write path knows
    it; older rows predate the field, so anything missing or malformed
    falls back to ``1`` (the first version of a document). The frontend
    only uses the version for cache ordering — invalidation itself keys on
    ``entity`` + ``id`` — so the fallback stays a valid hint.
    """
    candidates: list[Any] = []
    if isinstance(payload, dict):
        candidates.append(payload.get("version"))
        values = payload.get("values")
        if isinstance(values, dict):
            candidates.append(values.get("version"))
    for candidate in candidates:
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, int) and candidate >= 1:
            return candidate
    return 1


def build_realtime_hint(
    *,
    tenant_id: UUID | str,
    event_type: str,
    entity_key: str | None,
    document_id: UUID | str | None,
    payload: Any,
) -> dict[str, Any] | None:
    """Build the ``realtime_hints`` payload, or ``None`` when silent.

    Returns ``{tenant_id, entity, id, version, event}`` for entity events
    with a document target, ``None`` otherwise. Never raises: malformed
    rows are logged by the caller and skipped.
    """
    kind = hint_event_kind(event_type)
    if kind is None or not entity_key or document_id is None:
        return None
    return {
        "tenant_id": str(tenant_id),
        "entity": str(entity_key),
        "id": str(document_id),
        "version": _coerce_version(payload),
        "event": kind,
    }


async def publish_hint_for_row(connection: Any, row: Any) -> None:
    """Notify ``realtime_hints`` for one claimed outbox row (same transaction).

    ``row`` is the asyncpg record the dispatcher already locked
    (``id, tenant_id, event_type, entity_key, document_id, payload``).
    Rows without a hint (custom events, workflow transitions, missing
    targets) are skipped silently. **Never raises**: a failed ``pg_notify``
    is logged and the outbox move still commits.
    """
    try:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            payload = {}
        hint = build_realtime_hint(
            tenant_id=row["tenant_id"],
            event_type=row["event_type"],
            entity_key=row["entity_key"],
            document_id=row["document_id"],
            payload=payload,
        )
        if hint is None:
            return
        await connection.execute("SELECT pg_notify($1, $2)", REALTIME_CHANNEL, json.dumps(hint))
    except Exception:
        logger.warning("realtime hint notify failed; outbox move continues", exc_info=True)
