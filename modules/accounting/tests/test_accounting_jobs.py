"""Period-housekeeping job tests (issue #59 review, item 13).

`period_check` tops up missing months (reporting how many it created)
and warns about open periods ending within seven days through the
outbox. Dates derive from today, so the suite never depends on the
calendar.
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_accounting.jobs import PERIOD_EVENT, period_check
from test_accounting_helpers import ADMIN_DSN

pytestmark = pytest.mark.db


async def _outbox(admin: asyncpg.Connection, tenant_id: UUID) -> list[Any]:
    return await admin.fetch(
        "SELECT event_type, entity_key, document_id, payload"
        " FROM events.outbox WHERE tenant_id = $1 AND event_type = $2 ORDER BY created_at",
        tenant_id,
        PERIOD_EVENT,
    )


async def test_period_check_tops_up_and_warns(
    accounting_tenants: dict[str, Any],
) -> None:
    tenant_id = accounting_tenants["tenant_id"]
    today = date.today()
    month_name = f"{today.year}-{today.month:02d}"
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        year_id = await admin.fetchval(
            "INSERT INTO accounting.fiscal_year"
            " (tenant_id, name, year_name, start_date, end_date, owner_id)"
            " VALUES ($1, 'FY-JOB', 'FY-JOB', $2, $3, $1) RETURNING id",
            tenant_id,
            today - timedelta(days=60),
            today + timedelta(days=300),
        )
        # One custom month ending in three days: the generator skips it
        # by name, and the job warns about exactly this period.
        await admin.execute(
            "INSERT INTO accounting.fiscal_period"
            " (tenant_id, name, fiscal_year, period_name, start_date, end_date, owner_id)"
            " VALUES ($1, $2, $3, $2, $4, $5, $1)",
            tenant_id,
            month_name,
            UUID(str(year_id)),
            date(today.year, today.month, 1),
            today + timedelta(days=3),
        )
        ctx = SimpleNamespace(connection=admin, tenant_id=tenant_id)
        first = await period_check(ctx)
        assert first["topped"] >= 1
        assert first["warned"] == 1
        events = await _outbox(admin, tenant_id)
        assert len(events) == 1
        assert events[0]["document_id"] is not None

        second = await period_check(ctx)
        assert second["topped"] == 0
        assert second["warned"] == 1
    finally:
        await admin.close()
