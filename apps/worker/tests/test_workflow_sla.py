"""The workflow SLA scan carries on past a table it cannot read (issue #418)."""

from __future__ import annotations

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
