"""Reports are on the clock of who asks for them (issue #538)."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.time_zones import use_time_zone
from erp_reporting import query_reports
from fastapi import FastAPI
from reporting_helpers import ADMIN_DSN, WIDGET, app_for, make_widget, write_query_repo
from test_reporting_query import run_report_direct
from test_reporting_runs import _run_handler

pytestmark = pytest.mark.db

QUERY = "/api/v1/reporting/run/query/t99.widgets_by_status"
BUILDER = "/api/v1/reporting/run/builder"
RUNS = "/api/v1/reporting/runs"
BUDAPEST = "Europe/Budapest"
KOLKATA = "Asia/Kolkata"

SQL = (
    "SELECT id, widget_name, created_at, created_at::date AS day, current_date AS today"
    " FROM t99.widget WHERE tenant_id = :tenant_id AND created_at >= :since"
)


async def _in(zone: str, app: FastAPI, method: str, path: str, body: Any = None) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        answer = await client.request(method, path, json=body, headers={"Time-Zone": zone})
    assert answer.status_code in (200, 202), answer.text
    return answer


@pytest_asyncio.fixture
async def widgets(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Two widgets around the doubled hour of Budapest, and a report about them."""
    member: dict[str, Any] = seed["tenant_a"]
    write_query_repo(
        tmp_path,
        SQL,
        parameters=[{"name": "since", "type": "datetime", "required": True}],
        columns=["id", "widget_name", "created_at", "day", "today"],
    )
    monkeypatch.setattr(query_reports, "_repo_root", lambda: tmp_path)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload) VALUES"
            ' ($1, $2, \'custom_field\', \'{"name": "due", "type": "datetime"}\')',
            member["tenant_id"],
            WIDGET,
        )
        for name, made in (
            ("Evening", datetime(2026, 10, 24, 22, 30, tzinfo=UTC)),
            ("Night", datetime(2026, 10, 25, 1, 30, tzinfo=UTC)),
        ):
            widget = await make_widget(admin, member["tenant_id"], name)
            await admin.execute(
                "UPDATE t99.widget SET created_at = $2, custom = $3::jsonb WHERE id = $1",
                widget,
                made,
                json.dumps({"due": str(made)}),
            )
        invalidate_all_cached()
        yield member
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", member["tenant_id"]
        )
        invalidate_all_cached()
        await admin.close()


async def test_a_query_report_has_the_days_and_times_of_who_runs_it(
    widgets: dict[str, Any],
) -> None:
    app = app_for(widgets)

    async def run(zone: str, since: str) -> list[dict[str, Any]]:
        answer = await _in(zone, app, "POST", QUERY, {"params": {"since": since}})
        rows: list[dict[str, Any]] = answer.json()["rows"]
        return sorted(rows, key=lambda row: str(row["widget_name"]))

    evening, night = await run(BUDAPEST, "2026-10-25T00:30")
    assert (evening["created_at"], evening["day"]) == ("2026-10-25T00:30:00+02:00", "2026-10-25")
    assert (night["created_at"], night["day"]) == ("2026-10-25T02:30:00+01:00", "2026-10-25")

    evening, night = await run("UTC", "2026-10-24T22:30")
    assert (evening["created_at"], evening["day"]) == ("2026-10-24T22:30:00+00:00", "2026-10-24")

    # The parameter is a time of the person as well: this one is after "Evening".
    assert [row["widget_name"] for row in await run("UTC", "2026-10-25T00:30")] == ["Night"]
    assert len(await run(KOLKATA, "2026-10-25T04:00")) == 2
    assert len(await run(KOLKATA, "2026-10-25T04:01")) == 1
    # One with an offset names its moment, whoever asks.
    assert len(await run(KOLKATA, "2026-10-25T00:30:00+02:00")) == 2


async def test_current_date_is_the_day_of_who_runs_it(widgets: dict[str, Any]) -> None:
    app = app_for(widgets)
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):  # never on the same day
        before = _today(zone)
        answer = await _in(zone, app, "POST", QUERY, {"params": {"since": "2020-01-01T00:00Z"}})
        assert answer.json()["rows"][0]["today"] in {before, _today(zone)}


async def test_a_query_report_leaves_no_zone_behind(widgets: dict[str, Any]) -> None:
    """What comes after it in the same transaction counts days as before."""
    report = query_reports.load_query_report("t99.widgets_by_status")
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        async with connection.transaction():
            await connection.execute("SET LOCAL TimeZone = 'Asia/Tokyo'")
            with use_time_zone(BUDAPEST):
                answer = await run_report_direct(
                    connection,
                    report,
                    {"since": "2020-01-01"},
                    tenant_id=widgets["tenant_id"],
                    user_id=widgets["user_id"],
                )
            assert len(answer["rows"]) == 2
            assert await connection.fetchval("SELECT current_setting('TimeZone')") == "Asia/Tokyo"
    finally:
        await connection.close()


def _today(zone: str) -> str:
    return str(datetime.now(ZoneInfo(zone)).date())


async def test_a_file_written_later_has_the_times_of_who_asked(
    widgets: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker has no browser; the order carries the zone. A field of the tenant too."""
    from erp_reporting import jobs

    files: list[bytes] = []
    monkeypatch.setattr(jobs, "upload_result_bytes", lambda _s, _k, data, **_: files.append(data))
    app = app_for(widgets)
    definition = {"fields": ["widget_name", "created_at", "due"], "limit": 50}
    order = {"kind": "export", "format": "csv", "entity_key": WIDGET, "definition": definition}
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for zone, times in (
            (BUDAPEST, ["2026-10-25T00:30:00+02:00", "2026-10-25T02:30:00+01:00"]),
            (KOLKATA, ["2026-10-25T04:00:00+05:30", "2026-10-25T07:00:00+05:30"]),
        ):
            run = (await _in(zone, app, "POST", RUNS, order)).json()["run_id"]
            outcome, _ = await _run_handler(admin, widgets["tenant_id"], UUID(run))
            assert outcome["status"] == "done", outcome
            rows = list(csv.reader(io.StringIO(files[-1].decode("utf-8-sig"))))[1:]
            assert sorted(rows) == [
                ["Evening", times[0], times[0]],
                ["Night", times[1], times[1]],
            ]
            screen = (
                await _in(zone, app, "POST", BUILDER, {"entity": WIDGET, "definition": definition})
            ).json()
            assert sorted(row["due"] for row in screen["rows"]) == times
    finally:
        await admin.close()
