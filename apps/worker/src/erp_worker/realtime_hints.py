"""Realtime hint publisher fed by the outbox dispatcher (``ARCHITECTURE.md`` §17.3).

Live updates are **invalidation hints, not data**: when the dispatcher
moves outbox rows it also runs ``pg_notify('realtime_hints', ...)`` with
``{tenant_id, entity, id, version, event}`` — the post-write document
version the write path stored in the outbox payload — so a hint is never
sent for a rolled-back change. The API fans the channel out to SSE
subscribers (``apps/api/src/erp_api/realtime.py``), which refetch through
the API — the hint itself carries no field values.

Delivery is best-effort: each notify runs in its own savepoint, so a
failed notify (for example an over-long payload) rolls back only the
savepoint and the outbox move still commits. A notify-queue-full error at
commit time cannot be caught here — the whole dispatch transaction then
fails and retries, which is accepted: ``pgmq.send`` rolls back with it,
so redelivery stays at-least-once and nothing is ever lost.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core.db import EngineConnection
from erp_core.realtime import REALTIME_CHANNEL

logger = logging.getLogger(__name__)

__all__ = [
    "REALTIME_CHANNEL",
    "REALTIME_EVENT_KINDS",
    "build_realtime_hint",
    "hint_event_kind",
    "publish_hint_for_row",
    "publish_hints_for_batch",
]

#: Outbox suffixes that produce a hint with their own kind. Workflow state
#: events (``{entity}.workflow.{state}`` and ``{entity}.workflow.transition``)
#: map to ``updated`` instead (see :func:`hint_event_kind`): a transition
#: that leaves ``docstatus`` alone emits no lifecycle row, and without the
#: mapping a Draft → Approved transition would never refresh other browsers.
REALTIME_EVENT_KINDS: Final[tuple[str, ...]] = (
    "created",
    "updated",
    "submitted",
    "cancelled",
    "deleted",
)

#: Infix marking workflow events: ``{entity}.workflow.{state}`` and the
#: ``{entity}.workflow.transition`` row the write path always emits first.
WORKFLOW_INFIX: Final[str] = ".workflow."

#: Priority when one document contributes several hint rows to a batch
#: (lower wins): the lifecycle row names the change best, so it beats the
#: accompanying workflow rows, which all collapse to ``updated``.
_EVENT_PRIORITY: Final[dict[str, int]] = {
    "submitted": 0,
    "cancelled": 0,
    "deleted": 1,
    "created": 2,
    "updated": 3,
}


def hint_event_kind(event_type: str) -> str | None:
    """Return the hint kind for ``event_type``, or ``None`` to stay silent.

    The five document lifecycle suffixes keep their kind; workflow events
    (``{entity}.workflow.{state}``, ``{entity}.workflow.transition``) map
    to ``updated``. Custom events (``ctx.emit``) return ``None``.
    """
    if not isinstance(event_type, str) or not event_type:
        return None
    if WORKFLOW_INFIX in event_type:
        return "updated"
    kind = event_type.rpartition(".")[2]
    return kind if kind in REALTIME_EVENT_KINDS else None


def _coerce_version(payload: Any) -> int | None:
    """Read the post-write document version the write path stored, if any.

    Lifecycle events carry the exact version in the top-level ``version``
    member (see ``_flush_hook_side_effects``); comment events carry the
    comment row's version the same way. Anything else (older rows, custom
    events) yields ``None`` and stays silent — versions are never
    fabricated, so a hint always names the record's real version.
    """
    if isinstance(payload, Mapping):
        version = payload.get("version")
        if isinstance(version, bool):
            return None
        if isinstance(version, int) and version >= 1:
            return version
    return None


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
    with a document target and a real version, ``None`` otherwise. Never
    raises: malformed rows are skipped by the caller.
    """
    kind = hint_event_kind(event_type)
    if kind is None or not entity_key or document_id is None:
        return None
    version = _coerce_version(payload)
    if version is None:
        return None
    return {
        "tenant_id": str(tenant_id),
        "entity": str(entity_key),
        "id": str(document_id),
        "version": version,
        "event": kind,
    }


def _row_hint(row: Any) -> dict[str, Any] | None:
    """Build the hint for one claimed outbox row, swallowing parse errors."""
    try:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            payload = {}
        return build_realtime_hint(
            tenant_id=row["tenant_id"],
            event_type=row["event_type"],
            entity_key=row["entity_key"],
            document_id=row["document_id"],
            payload=payload,
        )
    except Exception:
        logger.warning("realtime hint skipped for malformed outbox row", exc_info=True)
        return None


def select_batch_hints(rows: Sequence[Any]) -> list[dict[str, Any]]:
    """Pick at most one hint per document for a dispatch batch (pure).

    A workflow transition emits up to three rows for one document
    (``workflow.transition``, ``workflow.{state}``, plus
    ``submitted``/``cancelled`` when ``docstatus`` moves); the batch must
    notify once, naming the highest version seen and the most informative
    kind (lifecycle beats workflow-derived ``updated``).
    """
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        hint = _row_hint(row)
        if hint is None:
            continue
        key = (hint["entity"], hint["id"])
        current = best.get(key)
        if current is None:
            best[key] = hint
            continue
        if hint["version"] > current["version"] or (
            hint["version"] == current["version"]
            and _EVENT_PRIORITY.get(hint["event"], 9) < _EVENT_PRIORITY.get(current["event"], 9)
        ):
            best[key] = hint
    return list(best.values())


async def _notify_hint(connection: EngineConnection, hint: dict[str, Any]) -> None:
    """Run one ``pg_notify`` in its own savepoint; never raises.

    A failed notify rolls back only the savepoint, so the dispatcher's
    outer transaction — and the outbox move — survives it.
    """
    try:
        async with connection.transaction():
            await connection.execute("SELECT pg_notify($1, $2)", REALTIME_CHANNEL, json.dumps(hint))
    except Exception:
        logger.warning("realtime hint notify failed; outbox move continues", exc_info=True)


async def publish_hints_for_batch(connection: EngineConnection, rows: Sequence[Any]) -> None:
    """Notify ``realtime_hints`` for a dispatch batch (same transaction).

    At most one notify per document (see :func:`select_batch_hints`), each
    in its own savepoint. **Never raises**: failed notifies are logged and
    the outbox move still commits.
    """
    for hint in select_batch_hints(rows):
        await _notify_hint(connection, hint)


async def publish_hint_for_row(connection: EngineConnection, row: Any) -> None:
    """Notify ``realtime_hints`` for one claimed outbox row (same transaction).

    Kept for single-row callers; batch dispatch prefers
    :func:`publish_hints_for_batch` so one document notifies once. Never
    raises — see :func:`_notify_hint`.
    """
    hint = _row_hint(row)
    if hint is None:
        return
    await _notify_hint(connection, hint)
