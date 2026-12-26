"""Administrators hear about a workflow that blocks its documents (issue #424)."""

from __future__ import annotations

from dataclasses import asdict, replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from erp_core.events import WorkerEvent
from erp_core.i18n import LocalizedText, Message
from erp_core.metadata.customizations import WORKFLOW_INVALID_EVENT, WORKFLOW_STEPS_EVENT
from erp_notifications.alerts import handlers, warn_invalid_workflow
from test_notifications_api import _EngineScope, notify_seed

pytestmark = pytest.mark.db

__all__ = ["notify_seed"]


def _event(tenant_id: Any) -> WorkerEvent:
    return WorkerEvent(
        event_id=uuid4(),
        tenant_id=tenant_id,
        event_type=WORKFLOW_INVALID_EVENT,
        entity_key=None,
        document_id=None,
        payload={
            "entity": "purchasing.PurchaseOrder",
            "reason": "state 'New' locks unknown field 'x_gone'",
            "problem": asdict(
                LocalizedText(
                    messages=[
                        Message(
                            "workflow.problem.unknown_field", {"state": "New", "field": "x_gone"}
                        )
                    ]
                )
            ),
        },
    )


def test_the_handler_listens_to_the_upgrade_event() -> None:
    [(_, handler)] = handlers.handlers_for(WORKFLOW_INVALID_EVENT)
    assert handler is warn_invalid_workflow


async def test_every_tenant_admin_gets_the_reason(notify_seed: dict[str, Any]) -> None:
    member = notify_seed["member"]
    async with _EngineScope(member["tenant_id"]) as conn:
        ctx = SimpleNamespace(connection=conn, tenant_id=str(member["tenant_id"]))
        assert await warn_invalid_workflow(_event(member["tenant_id"]), ctx) == {"notified": 1}
        rows = await conn.fetch(
            "SELECT user_id, subject, body_text FROM notifications.notification"
            " WHERE tenant_id = $1",
            member["tenant_id"],
        )
    [row] = rows
    assert row["user_id"] == member["user_id"]
    assert row["subject"] == "Approvals of Purchase Order are blocked"
    assert "Details: state 'New' locks unknown field 'x_gone'" in row["body_text"]


async def test_the_company_language_is_used(notify_seed: dict[str, Any]) -> None:
    tenant_id = notify_seed["member"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        await conn.execute(
            "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", tenant_id
        )
        ctx = SimpleNamespace(connection=conn, tenant_id=str(tenant_id))
        await warn_invalid_workflow(_event(tenant_id), ctx)
        row = await conn.fetchrow(
            "SELECT subject, body_text FROM notifications.notification WHERE tenant_id = $1",
            tenant_id,
        )
    assert row["subject"] == "A(z) Beszerzési rendelés jóváhagyásai le vannak tiltva"
    assert "a(z) „New” állapot ismeretlen mezőt zárol: x_gone" in row["body_text"]


async def test_a_problem_without_a_message_keeps_its_text(notify_seed: dict[str, Any]) -> None:
    tenant_id = notify_seed["member"]["tenant_id"]
    event = _event(tenant_id)
    event.payload["problem"] = asdict(LocalizedText("no states"))
    async with _EngineScope(tenant_id) as conn:
        ctx = SimpleNamespace(connection=conn, tenant_id=str(tenant_id))
        await warn_invalid_workflow(event, ctx)
        body = await conn.fetchval(
            "SELECT body_text FROM notifications.notification WHERE tenant_id = $1", tenant_id
        )
    assert "Details: no states" in body


async def test_a_tenant_without_an_administrator_is_no_failure(
    notify_seed: dict[str, Any],
) -> None:
    tenant_id = notify_seed["member"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        await conn.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
        ctx = SimpleNamespace(connection=conn, tenant_id=str(tenant_id))
        assert await warn_invalid_workflow(_event(tenant_id), ctx) == {"notified": 0}


async def test_new_module_steps_are_announced(notify_seed: dict[str, Any]) -> None:
    [(_, handler)] = handlers.handlers_for(WORKFLOW_STEPS_EVENT)
    member = notify_seed["member"]
    event = replace(
        _event(member["tenant_id"]),
        event_type=WORKFLOW_STEPS_EVENT,
        payload={"entity": "sales.SalesOrder", "steps": ["Revise: Rejected → Draft"]},
    )
    async with _EngineScope(member["tenant_id"]) as conn:
        ctx = SimpleNamespace(connection=conn, tenant_id=str(member["tenant_id"]))
        assert await handler(event, ctx) == {"notified": 1}
        body = await conn.fetchval(
            "SELECT body_text FROM notifications.notification WHERE tenant_id = $1",
            member["tenant_id"],
        )
    assert "The module now offers Revise: Rejected → Draft" in body
