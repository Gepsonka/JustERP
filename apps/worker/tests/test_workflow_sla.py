"""The workflow SLA scan carries on past a table it cannot read (issue #418)."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import asyncpg
import pytest
from erp_worker import workflow_sla

pytestmark = pytest.mark.db


async def test_an_unreadable_table_does_not_abort_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _workflows(_connection: object, *, tenant_id: object) -> list[Any]:
        return [("t418.Gone", "t418.gone", [{"name": "Pending", "sla_hours": 1.0}])]

    monkeypatch.setattr(workflow_sla, "_effective_workflows", _workflows)
    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        async with connection.transaction():
            result = await workflow_sla.check_workflow_sla(connection, tenant_id=uuid.uuid4())
            assert result["breached"] == 0
            assert await connection.fetchval("SELECT 1") == 1
    finally:
        await connection.close()


async def test_a_flagged_workflow_keeps_its_deadlines() -> None:
    """An invalid workflow blocks its documents, so the waiting must still escalate (#424)."""
    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    transaction = connection.transaction()
    await transaction.start()
    try:
        tenant_id = await connection.fetchval(
            "INSERT INTO core.tenant (name, slug) VALUES ('SLA', $1) RETURNING id",
            f"sla-{uuid.uuid4().hex[:12]}",
        )
        entity = await connection.fetchval(
            "SELECT key FROM meta.entity WHERE is_active AND NOT is_child ORDER BY key LIMIT 1"
        )
        await connection.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload, is_orphaned)"
            " VALUES ($1, $2, 'workflow', $3::jsonb, true)",
            tenant_id,
            entity,
            json.dumps({"states": [{"name": "Waiting", "sla_hours": 4}]}),
        )
        found = await workflow_sla._effective_workflows(connection, tenant_id=tenant_id)
        assert [states for key, _, states in found if key == entity] == [
            [{"name": "Waiting", "sla_hours": 4.0}]
        ]
    finally:
        await transaction.rollback()
        await connection.close()
