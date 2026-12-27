"""Times in files are on the clock of who imports and exports (issue #538)."""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from test_import_export_transfer import (  # noqa: F401 fixtures
    ADMIN_DSN,
    EXPORT,
    IMPORT,
    WIDGET,
    _app_for,
    _close_engine_pool,
    _request,
    seed,
)

pytestmark = pytest.mark.db

BUDAPEST = "Europe/Budapest"


@pytest_asyncio.fixture
async def admin(seed: dict[str, Any]) -> AsyncIterator[asyncpg.Connection]:  # noqa: F811
    """A connection; widgets have a time field of their own."""
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        await connection.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
            " VALUES ($1, 'due_at', 't99', 'datetime', 'Due', 'custom')",
            WIDGET,
        )
        invalidate_all_cached()
        yield connection
    finally:
        await connection.execute(
            "DELETE FROM meta.field WHERE entity_key = $1 AND fieldname = 'due_at'", WIDGET
        )
        invalidate_all_cached()
        await connection.close()


async def _in(app: FastAPI, zone: str, method: str, path: str, **more: Any) -> httpx.Response:
    answer = await _request(app, method, path, headers={"Time-Zone": zone}, **more)
    assert answer.status_code in (200, 201), answer.text
    return answer


async def _import(app: FastAPI, zone: str, dues: list[str], *, prefix: str) -> dict[str, Any]:
    rows = "".join(f"{prefix}{number},{due}\n" for number, due in enumerate(dues))
    file = {"file": ("widgets.csv", f"Name,Due\n{rows}".encode(), "text/csv")}
    job = (await _in(app, zone, "POST", IMPORT, files=file)).json()["job"]
    options = {"column_mapping": {"Name": "widget_name", "Due": "due_at"}, "mode": "create"}
    ran = await _in(app, zone, "POST", f"{IMPORT}/{job['id']}/run", json=options)
    result: dict[str, Any] = ran.json()
    return result


async def _stored(admin: asyncpg.Connection, member: dict[str, Any], prefix: str) -> list[Any]:
    rows = await admin.fetch(
        "SELECT (custom ->> 'due_at')::timestamptz AT TIME ZONE 'UTC' AS due FROM t99.widget"
        " WHERE tenant_id = $1 AND widget_name LIKE $2 || '%' ORDER BY widget_name",
        member["tenant_id"],
        prefix,
    )
    return [f"{row['due']:%Y-%m-%d %H:%M}" for row in rows]


async def test_a_time_is_one_of_the_person_unless_it_names_its_offset(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    app = _app_for(seed["tenant_a"])
    dues = [
        "2026-07-01 10:00",
        "2026-03-29 02:30",  # this hour is left out
        "2026-10-25 02:30",  # this one comes twice
        "2026-10-25T02:30:00+01:00",
        "2026-07-01T10:00:00Z",
        "2026-07-01",
    ]
    await _import(app, BUDAPEST, dues, prefix="H")
    assert await _stored(admin, seed["tenant_a"], "H") == [
        "2026-07-01 08:00",
        "2026-03-29 01:30",
        "2026-10-25 00:30",
        "2026-10-25 01:30",
        "2026-07-01 10:00",
        "2026-06-30 22:00",
    ]


async def test_an_export_is_read_back_as_the_same_moments(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    member = seed["tenant_a"]
    app = _app_for(member)
    moments = ["2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z", "2026-07-01T08:00:00Z"]
    await _import(app, BUDAPEST, moments, prefix="A")
    wish = {"format": "csv", "columns": ["widget_name", "due_at"]}
    job = (await _in(app, BUDAPEST, "POST", EXPORT, json=wish)).json()
    text = (await _in(app, BUDAPEST, "GET", f"{EXPORT}/{job['job_id']}/download")).text
    written = sorted((row[0], row[1]) for row in list(csv.reader(io.StringIO(text)))[1:])
    assert [due for _, due in written] == [
        "2026-10-25T02:30:00+02:00",
        "2026-10-25T02:30:00+01:00",
        "2026-07-01T10:00:00+02:00",
    ]
    # Somebody in another zone reads the same file.
    await _import(app, "Asia/Kolkata", [due for _, due in written], prefix="B")
    assert await _stored(admin, member, "B") == await _stored(admin, member, "A")
