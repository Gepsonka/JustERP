"""Times in files are on the clock of who imports and exports (issue #538)."""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from datetime import date, datetime
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from openpyxl import Workbook  # type: ignore[import-untyped]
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


def _csv(dues: list[str], *, prefix: str) -> bytes:
    rows = "".join(f"{prefix}{number},{due}\n" for number, due in enumerate(dues))
    return f"Name,Due\n{rows}".encode()


async def _preview(app: FastAPI, zone: str, data: bytes, *, name: str = "w.csv") -> dict[str, Any]:
    file = {"file": (name, data, "application/octet-stream")}
    body: dict[str, Any] = (await _in(app, zone, "POST", IMPORT, files=file)).json()
    return body


async def _import(
    app: FastAPI, zone: str, dues: list[str], *, prefix: str, data: bytes | None = None
) -> dict[str, Any]:
    name = "w.csv" if data is None else "w.xlsx"
    job = (await _preview(app, zone, data or _csv(dues, prefix=prefix), name=name))["job"]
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


#: Two that need no word, one in each kind of clock change, and one that names its offset.
DUES = [
    "2026-07-01 10:00",
    "2026-03-29 02:30",
    "2026-10-25 02:30",
    "2026-10-25T02:30:00+01:00",
]


async def test_the_preview_shows_what_will_be_stored(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    app = _app_for(seed["tenant_a"])
    for zone, prefix, shown, notes, stored in (
        (
            BUDAPEST,
            "P",
            [
                "July 1, 2026, 10:00",
                "March 29, 2026, 3:30",
                "October 25, 2026, 2:30",
                "October 25, 2026, 2:30",
            ],
            {3: "does not exist", 4: "comes twice"},
            ["2026-07-01 08:00", "2026-03-29 01:30", "2026-10-25 00:30", "2026-10-25 01:30"],
        ),
        (
            "Asia/Kolkata",
            "Q",
            [
                "July 1, 2026, 10:00",
                "March 29, 2026, 2:30",
                "October 25, 2026, 2:30",
                "October 25, 2026, 7:00",
            ],
            {},
            ["2026-07-01 04:30", "2026-03-28 21:00", "2026-10-24 21:00", "2026-10-25 01:30"],
        ),
    ):
        preview = await _preview(app, zone, _csv(DUES, prefix=prefix))
        assert preview["reading"]["time_zone"] == zone
        [column] = preview["reading"]["columns"]
        for value, text in zip(column["values"], shown, strict=True):
            assert value["read"].startswith(text), value
            assert notes.get(value["row"], "") in value.get("note", "")
        assert {value["row"] for value in column["values"] if "note" in value} == set(notes)
        # The table of the first rows says the same.
        rows = [row["values"]["due_at"] for row in preview["rows"]]
        if zone == BUDAPEST:
            assert [column["values"][n]["read"][-7:] for n in (2, 3)] == ["(UTC+2)", "(UTC+1)"]
            assert rows == [
                "2026-07-01 10:00",
                "2026-03-29 03:30",
                "2026-10-25 02:30 (UTC+2)",
                "2026-10-25 02:30 (UTC+1)",
            ]
        await _import(app, zone, DUES, prefix=prefix)
        assert await _stored(admin, seed["tenant_a"], prefix) == stored


async def test_a_clock_change_far_down_in_the_file_is_told(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    dues = [f"2026-07-{day:02} 10:00" for day in range(1, 29)]
    dues += ["2026-10-25 02:30", "2026-03-29 02:30"]
    preview = await _preview(_app_for(seed["tenant_a"]), BUDAPEST, _csv(dues, prefix="F"))
    [column] = preview["reading"]["columns"]
    assert [value["row"] for value in column["values"] if "note" in value] == [30, 31]


async def test_a_file_without_times_names_no_zone(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    preview = await _preview(_app_for(seed["tenant_a"]), BUDAPEST, b"Name\nA\n")
    assert preview["reading"]["time_zone"] is None


async def test_the_cells_of_a_workbook_are_times_of_the_person_too(
    seed: dict[str, Any],  # noqa: F811
    admin: asyncpg.Connection,
) -> None:
    """A workbook has no zones, and a day in one is its beginning."""
    book, buffer = Workbook(), io.BytesIO()
    book.active.append(["Name", "Due"])
    book.active.append(["W0", datetime(2026, 7, 1, 10)])  # noqa: DTZ001 a workbook has no zones
    book.active.append(["W1", date(2026, 7, 1)])
    book.save(buffer)
    app = _app_for(seed["tenant_a"])
    await _import(app, BUDAPEST, [], prefix="W", data=buffer.getvalue())
    assert await _stored(admin, seed["tenant_a"], "W") == ["2026-07-01 08:00", "2026-06-30 22:00"]
