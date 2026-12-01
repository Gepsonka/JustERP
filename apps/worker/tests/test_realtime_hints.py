"""Tests for the realtime hint publisher (``ARCHITECTURE.md`` §17.3).

Unit tests only: the dispatcher integration (queue transport + ``dispatched_at``)
stays in ``test_dispatcher.py`` (owned by ticket #325). The savepoint and
end-to-end dispatch proofs run against the test database in
``test_realtime_dispatch.py``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from erp_worker.realtime_hints import (
    REALTIME_CHANNEL,
    build_realtime_hint,
    hint_event_kind,
    publish_hints_for_batch,
    select_batch_hints,
)


class FakeConnection:
    """Records ``pg_notify`` payloads; optionally fails once."""

    def __init__(self, *, fail_notify: bool = False) -> None:
        self.notifies: list[tuple[str, dict[str, Any]]] = []
        self.fail_notify = fail_notify
        self.savepoints = 0

    def transaction(self) -> Any:
        connection = self

        class _Savepoint:
            async def __aenter__(self) -> Any:
                connection.savepoints += 1
                return None

            async def __aexit__(self, *args: object) -> bool:
                return False

        return _Savepoint()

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
    payload: Any = '{"version": 3}',
) -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "tenant_id": tenant_id if tenant_id is not None else uuid.uuid4(),
        "event_type": event_type,
        "entity_key": entity_key,
        "document_id": document_id if document_id is not None else uuid.uuid4(),
        "payload": payload if isinstance(payload, str) else json.dumps(payload),
    }


def test_hint_event_kind_accepts_lifecycle_and_workflow() -> None:
    for kind in ("created", "updated", "submitted", "cancelled", "deleted"):
        assert hint_event_kind(f"t99.Widget.{kind}") == kind
    assert hint_event_kind("t99.Widget.workflow.Approved") == "updated"
    assert hint_event_kind("t99.Widget.workflow.transition") == "updated"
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


def test_build_hint_requires_a_real_version() -> None:
    base: dict[str, Any] = {
        "tenant_id": uuid.uuid4(),
        "event_type": "t99.Widget.created",
        "entity_key": "t99.Widget",
        "document_id": uuid.uuid4(),
    }
    # Versions are never fabricated: without the write path's post-write
    # version the row stays silent instead of guessing.
    bad: list[Any] = [{}, {"version": None}, {"version": "3"}, {"version": 0}, {"values": {}}]
    for payload in bad:
        assert build_realtime_hint(**base, payload=payload) is None


def test_build_hint_skips_rows_without_entity_target() -> None:
    assert (
        build_realtime_hint(
            tenant_id=uuid.uuid4(),
            event_type="t99.Widget.created",
            entity_key=None,
            document_id=uuid.uuid4(),
            payload={"version": 1},
        )
        is None
    )
    assert (
        build_realtime_hint(
            tenant_id=uuid.uuid4(),
            event_type="t99.Widget.created",
            entity_key="t99.Widget",
            document_id=None,
            payload={"version": 1},
        )
        is None
    )
    assert (
        build_realtime_hint(
            tenant_id=uuid.uuid4(),
            event_type="custom.event",
            entity_key="t99.Widget",
            document_id=uuid.uuid4(),
            payload={"version": 1},
        )
        is None
    )


def test_select_batch_hints_notifies_once_per_document() -> None:
    tenant_id = uuid.uuid4()
    document_id = uuid.uuid4()
    rows = [
        _row(
            "t99.Widget.workflow.transition",
            tenant_id=tenant_id,
            document_id=document_id,
            payload={"version": 2},
        ),
        _row(
            "t99.Widget.workflow.Approved",
            tenant_id=tenant_id,
            document_id=document_id,
            payload={"version": 2},
        ),
        _row(
            "t99.Widget.submitted",
            tenant_id=tenant_id,
            document_id=document_id,
            payload={"version": 2},
        ),
        _row("t99.Widget.created", payload={"version": 1}),
    ]
    hints = select_batch_hints(rows)
    by_id = {(hint["entity"], hint["id"]): hint for hint in hints}
    assert len(hints) == 2
    mine = by_id[("t99.Widget", str(document_id))]
    # One hint for the transitioned document, naming the lifecycle kind.
    assert mine["event"] == "submitted"
    assert mine["version"] == 2
    assert mine["tenant_id"] == str(tenant_id)


def test_select_batch_hints_keeps_highest_version() -> None:
    document_id = uuid.uuid4()
    rows = [
        _row("t99.Widget.created", document_id=document_id, payload={"version": 1}),
        _row("t99.Widget.updated", document_id=document_id, payload={"version": 2}),
    ]
    hints = select_batch_hints(rows)
    assert len(hints) == 1
    assert hints[0]["event"] == "updated"
    assert hints[0]["version"] == 2


async def test_publish_hints_for_batch_notifies_once_per_entity_event() -> None:
    connection = FakeConnection()
    tenant_id = uuid.uuid4()
    document_id = uuid.uuid4()
    await publish_hints_for_batch(
        connection,
        [
            _row(
                "t99.Widget.submitted",
                tenant_id=tenant_id,
                document_id=document_id,
                payload={"version": 2},
            )
        ],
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
    assert connection.savepoints == 1


async def test_publish_hints_for_batch_skips_versionless_rows() -> None:
    connection = FakeConnection()
    await publish_hints_for_batch(
        connection,
        [
            _row("inventory.stock.below_reorder"),
            _row("t99.Widget.created", entity_key=None),
            _row("t99.Widget.created", payload={}),
        ],
    )
    assert connection.notifies == []


async def test_failed_notify_never_blocks_the_outbox() -> None:
    connection = FakeConnection(fail_notify=True)
    # Must not raise: the dispatcher still marks the row dispatched.
    await publish_hints_for_batch(connection, [_row("t99.Widget.created")])
    assert connection.notifies == []
    assert connection.savepoints == 1
