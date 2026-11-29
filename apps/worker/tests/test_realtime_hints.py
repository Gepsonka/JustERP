"""Tests for the realtime hint publisher (``ARCHITECTURE.md`` §17.3).

Unit tests only: the dispatcher integration (pgmq + ``dispatched_at``)
stays in ``test_dispatcher.py`` (owned by ticket #325). These tests prove
the dispatcher emits **one hint per entity event** through a fake
connection that records ``pg_notify`` calls.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from erp_worker.realtime_hints import (
    REALTIME_CHANNEL,
    build_realtime_hint,
    hint_event_kind,
    publish_hint_for_row,
)


class FakeConnection:
    """Records ``pg_notify`` payloads; optionally fails once."""

    def __init__(self, *, fail_notify: bool = False) -> None:
        self.notifies: list[tuple[str, dict[str, Any]]] = []
        self.fail_notify = fail_notify

    async def execute(self, _sql: str, channel: str, payload: str) -> None:
        if self.fail_notify:
            raise RuntimeError("notify unavailable")
        assert channel == REALTIME_CHANNEL
        self.notifies.append((channel, json.loads(payload)))


def _row(
    event_type: str,
    *,
    entity_key: str | None = "t99.Widget",
    document_id: Any | None = None,
    tenant_id: Any | None = None,
    payload: Any = "{}",
) -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "tenant_id": tenant_id if tenant_id is not None else uuid.uuid4(),
        "event_type": event_type,
        "entity_key": entity_key,
        "document_id": document_id if document_id is not None else uuid.uuid4(),
        "payload": payload if isinstance(payload, str) else json.dumps(payload),
    }


def test_hint_event_kind_accepts_only_lifecycle_suffixes() -> None:
    for kind in ("created", "updated", "submitted", "cancelled", "deleted"):
        assert hint_event_kind(f"t99.Widget.{kind}") == kind
    assert hint_event_kind("t99.Widget.workflow.Approved") is None
    assert hint_event_kind("inventory.stock.below_reorder") is None
    assert hint_event_kind("core.Comment.mentioned") is None
    assert hint_event_kind("") is None


def test_build_hint_carries_tenant_entity_id_version_event() -> None:
    tenant_id = uuid.uuid4()
    document_id = uuid.uuid4()
    hint = build_realtime_hint(
        tenant_id=tenant_id,
        event_type="t99.Widget.updated",
        entity_key="t99.Widget",
        document_id=document_id,
        payload={"version": 4},
    )
    assert hint == {
        "tenant_id": str(tenant_id),
        "entity": "t99.Widget",
        "id": str(document_id),
        "version": 4,
        "event": "updated",
    }


def test_build_hint_falls_back_to_version_one() -> None:
    hint = build_realtime_hint(
        tenant_id=uuid.uuid4(),
        event_type="t99.Widget.created",
        entity_key="t99.Widget",
        document_id=uuid.uuid4(),
        payload={},
    )
    assert hint is not None
    assert hint["version"] == 1


def test_build_hint_skips_rows_without_entity_target() -> None:
    assert (
        build_realtime_hint(
            tenant_id=uuid.uuid4(),
            event_type="t99.Widget.created",
            entity_key=None,
            document_id=uuid.uuid4(),
            payload={},
        )
        is None
    )
    assert (
        build_realtime_hint(
            tenant_id=uuid.uuid4(),
            event_type="t99.Widget.created",
            entity_key="t99.Widget",
            document_id=None,
            payload={},
        )
        is None
    )
    assert (
        build_realtime_hint(
            tenant_id=uuid.uuid4(),
            event_type="custom.event",
            entity_key="t99.Widget",
            document_id=uuid.uuid4(),
            payload={},
        )
        is None
    )


async def test_publish_hint_for_row_notifies_once_per_entity_event() -> None:
    connection = FakeConnection()
    tenant_id = uuid.uuid4()
    document_id = uuid.uuid4()
    await publish_hint_for_row(
        connection,
        _row(
            "t99.Widget.submitted",
            tenant_id=tenant_id,
            document_id=document_id,
            payload={"version": 2},
        ),
    )
    assert len(connection.notifies) == 1
    channel, hint = connection.notifies[0]
    assert channel == REALTIME_CHANNEL
    assert hint == {
        "tenant_id": str(tenant_id),
        "entity": "t99.Widget",
        "id": str(document_id),
        "version": 2,
        "event": "submitted",
    }


async def test_publish_hint_skips_custom_and_workflow_events() -> None:
    connection = FakeConnection()
    await publish_hint_for_row(connection, _row("inventory.stock.below_reorder"))
    await publish_hint_for_row(connection, _row("t99.Widget.workflow.Approved"))
    await publish_hint_for_row(connection, _row("t99.Widget.created", entity_key=None))
    assert connection.notifies == []


async def test_failed_notify_never_blocks_the_outbox() -> None:
    connection = FakeConnection(fail_notify=True)
    # Must not raise: the dispatcher still marks the row dispatched.
    await publish_hint_for_row(connection, _row("t99.Widget.created"))
    assert connection.notifies == []
