"""Period-housekeeping job tests (issue #59 review, item 13).

`period_check` tops up missing months (reporting how many it created)
and warns about open periods ending within seven days through the
outbox. The warning query's ``CURRENT_DATE`` is proxied to fixed
mid-month, month-end, leap-day and year-end dates so the suite never
depends on the calendar.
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


class _FixedDateConnection:
    """Proxy that substitutes a fixed date for SQL ``CURRENT_DATE``.

    The job's warning query uses the database clock; the test needs fixed
    mid-month, month-end, leap-day and year-end cases without changing
    production code.
    """

    def __init__(self, connection: asyncpg.Connection, today: date) -> None:
        self._connection = connection
        self._today = today

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        if "CURRENT_DATE" in query:
            query = query.replace("CURRENT_DATE", "$3")
            return await self._connection.fetch(query, *args, self._today)
        return await self._connection.fetch(query, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def _month_end(day: date) -> date:
    following = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return following - timedelta(days=1)


@pytest.mark.parametrize(
    "today",
    [
        date(2026, 6, 15),  # mid-month: today + 3 stays in the month
        date(2026, 1, 31),  # last day: clamped to the month end
        date(2026, 2, 28),  # non-leap February month end
        date(2024, 2, 29),  # leap-day month end
        date(2026, 12, 31),  # year end
    ],
)
async def test_period_check_tops_up_and_warns(
    accounting_tenants: dict[str, Any], today: date
) -> None:
    tenant_id = accounting_tenants["tenant_id"]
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
        # One custom month ending at most three days out, clamped to the
        # current month so it can never spill into the generated next
        # month on the last days of a month.
        await admin.execute(
            "INSERT INTO accounting.fiscal_period"
            " (tenant_id, name, fiscal_year, period_name, start_date, end_date, owner_id)"
            " VALUES ($1, $2, $3, $2, $4, $5, $1)",
            tenant_id,
            month_name,
            UUID(str(year_id)),
            date(today.year, today.month, 1),
            min(today + timedelta(days=3), _month_end(today)),
        )
        ctx = SimpleNamespace(connection=_FixedDateConnection(admin, today), tenant_id=tenant_id)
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
