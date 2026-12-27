"""Imports of documents with gap-free numbers (issue #502).

A series with a field, such as ``{status}``, has a counter for each value. An
import locks all counters it needs before its first row, in one fixed order.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import hold_rows
from test_import_export_transfer import (  # noqa: F401 fixtures
    ADMIN_DSN,
    IMPORT,
    WIDGET,
    _app_for,
    _close_engine_pool,
    _request,
    _upload,
    seed,
)

pytestmark = pytest.mark.db

HOLD_COUNTER = "SELECT * FROM core.naming_counter WHERE series_key = ANY($1) FOR UPDATE"
MAPPING = {"Name": "widget_name", "Status": "status"}


@pytest_asyncio.fixture
async def admin(seed: dict[str, Any]) -> AsyncIterator[asyncpg.Connection]:  # noqa: F811
    """A connection; widgets are numbered without gaps, for each status apart."""
    tenant_id = seed["tenant_a"]["tenant_id"]
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        await connection.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'naming_override', $3::jsonb)",
            tenant_id,
            WIDGET,
            json.dumps({"series": "W-{status}-.###", "gap_free": True}),
        )
        invalidate_all_cached()
        yield connection
    finally:
        await connection.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await connection.close()


async def _job(app: Any, *statuses: str) -> str:
    rows = "".join(f"{status} widget,{status}\n" for status in statuses)
    uploaded = await _upload(app, f"Name,Status\n{rows}".encode(), "widgets.csv")
    assert uploaded.status_code == 201, uploaded.text
    job_id: str = uploaded.json()["job"]["id"]
    return job_id


async def _run(app: Any, job_id: str, *, atomic: bool = True) -> Any:
    options = {"column_mapping": MAPPING, "mode": "create", "atomic": atomic}
    return await _request(app, "POST", f"{IMPORT}/{job_id}/run", json=options)


async def _numbers(admin: asyncpg.Connection, member: dict[str, Any]) -> list[str]:
    rows = await admin.fetch(
        "SELECT name FROM t99.widget WHERE tenant_id = $1 ORDER BY name", member["tenant_id"]
    )
    return [row["name"] for row in rows]


async def test_two_imports_in_opposite_order(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    app = _app_for(seed["tenant_a"])
    assert (await _run(app, await _job(app, "Active", "Lead"))).status_code == 200
    jobs = [await _job(app, "Lead", "Active"), await _job(app, "Active", "Lead")]

    async with hold_rows(ADMIN_DSN, HOLD_COUNTER, ["W-Lead-"]) as queue:
        sent = []
        for waiting, job in enumerate(jobs, start=1):
            sent.append(asyncio.create_task(_run(app, job)))
            await queue.waiting(waiting)
    responses = await asyncio.wait_for(asyncio.gather(*sent), timeout=30)

    assert [response.status_code for response in responses] == [200, 200], [
        response.text for response in responses
    ]
    assert await _numbers(admin, seed["tenant_a"]) == [
        f"W-{status}-00{number}" for status in ("Active", "Lead") for number in (1, 2, 3)
    ]


async def test_wrong_rows_leave_no_gap(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    app = _app_for(seed["tenant_a"])

    refused = await _run(app, await _job(app, "Active", "Nonsense"))
    assert refused.status_code == 400, refused.text
    assert await _numbers(admin, seed["tenant_a"]) == []

    partly = await _run(app, await _job(app, "Active", "Nonsense", "Active"), atomic=False)
    assert partly.status_code == 200, partly.text
    assert await _numbers(admin, seed["tenant_a"]) == ["W-Active-001", "W-Active-002"]
