"""The order of a query report's rows (issue #639).

A report's own ``ORDER BY`` decides what is shown, exported and kept at the row
cap; rows it leaves tied come out the same each time. The plans PostgreSQL may
choose are forced by switching join methods off.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from erp_reporting import query_reports as reports
from reporting_helpers import (
    ADMIN_DSN,
    add_record_rule,
    make_widget,
    write_query_repo,
)
from test_reporting_query import run_report_direct

pytestmark = pytest.mark.db

#: Methods switched off, so that PostgreSQL must plan the report and the record-rule ``IN``
#: another way.
PLANS = {
    "default": (),
    "merge": ("hashjoin", "nestloop"),
    "hash": ("mergejoin", "nestloop"),
    "loop": ("hashjoin", "mergejoin"),
    "none": ("hashjoin", "mergejoin", "nestloop"),
    "scan": ("indexscan", "indexonlyscan", "bitmapscan"),
    "index": ("seqscan",),
}

_SELECT = "SELECT id, widget_name, status FROM t99.widget WHERE tenant_id = :tenant_id"


@pytest.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    yield connection
    await connection.close()


@pytest.fixture
def report_of(tmp_path: Any, monkeypatch: Any) -> Any:
    """A report over the widgets with the given SQL."""

    def _make(sql: str, **overrides: Any) -> Any:
        write_query_repo(tmp_path, sql, parameters=[], **overrides)
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        return reports.load_query_report("t99.widgets_by_status")

    return _make


async def _rows(
    admin: asyncpg.Connection, tenant: dict[str, Any], report: Any, plan: str = "default"
) -> list[dict[str, Any]]:
    async with admin.transaction():
        for method in PLANS[plan]:
            await admin.execute(f"SET LOCAL enable_{method} = off")
        payload = await run_report_direct(
            admin, report, {}, tenant_id=tenant["tenant_id"], user_id=tenant["user_id"]
        )
    rows: list[dict[str, Any]] = payload["rows"]
    return rows


async def _widgets(admin: asyncpg.Connection, tenant_id: UUID, count: int = 30) -> list[str]:
    """Widgets whose names run against the order of their ids."""
    names = [f"W-{number:03}" for number in range(count)]
    for name in reversed(names):
        await make_widget(admin, tenant_id, name)
    return names


@pytest.mark.parametrize("plan", PLANS)
@pytest.mark.parametrize("scope", ["rows", "aggregate"])
async def test_a_report_keeps_its_own_order(
    seed: dict[str, Any], admin: asyncpg.Connection, report_of: Any, plan: str, scope: str
) -> None:
    names = await _widgets(admin, seed["tenant_a"]["tenant_id"])
    report = report_of(
        f"{_SELECT} ORDER BY widget_name",
        scope=scope,
        record_id_column="id" if scope == "rows" else None,
    )
    rows = await _rows(admin, seed["tenant_a"], report, plan)
    assert [row["widget_name"] for row in rows] == names
    assert list(rows[0]) == ["id", "widget_name", "status"]


@pytest.mark.parametrize("plan", PLANS)
async def test_the_row_cap_keeps_the_first_rows(
    seed: dict[str, Any],
    admin: asyncpg.Connection,
    report_of: Any,
    monkeypatch: Any,
    plan: str,
) -> None:
    names = await _widgets(admin, seed["tenant_a"]["tenant_id"])
    monkeypatch.setattr(reports, "QUERY_MAX_ROWS", 5)
    report = report_of(f"{_SELECT} ORDER BY widget_name")
    async with admin.transaction():
        for method in PLANS[plan]:
            await admin.execute(f"SET LOCAL enable_{method} = off")
        payload = await run_report_direct(
            admin,
            report,
            {},
            tenant_id=seed["tenant_a"]["tenant_id"],
            user_id=seed["tenant_a"]["user_id"],
        )
    assert [row["widget_name"] for row in payload["rows"]] == names[:5]
    assert payload["total_rows"] == len(names)


@pytest.mark.parametrize("plan", PLANS)
async def test_hidden_rows_stay_hidden_and_the_others_stay_in_order(
    seed: dict[str, Any], admin: asyncpg.Connection, report_of: Any, plan: str
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    names = await _widgets(admin, tenant_id)
    await admin.execute(
        "UPDATE t99.widget SET status = 'Active' WHERE tenant_id = $1 AND widget_name >= 'W-020'",
        tenant_id,
    )
    await add_record_rule(
        admin, roles=["Tenant Admin"], filter={"field": "status", "op": "=", "value": "Lead"}
    )
    try:
        rows = await _rows(admin, seed["tenant_a"], report_of(f"{_SELECT} ORDER BY id"), plan)
        assert [row["widget_name"] for row in rows] == list(reversed(names[:20]))
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        invalidate_all_cached()


@pytest.mark.parametrize("order", ["", " ORDER BY status", " ORDER BY status LIMIT 20"])
async def test_tied_rows_come_out_the_same_each_time(
    seed: dict[str, Any], admin: asyncpg.Connection, report_of: Any, order: str
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _widgets(admin, tenant_id)
    report = report_of(f"{_SELECT}{order}")
    first = await _rows(admin, seed["tenant_a"], report)
    # Another place in the table for half of them, so a scan meets them in another order.
    await admin.execute(
        "UPDATE t99.widget SET notes = 'moved' WHERE tenant_id = $1 AND widget_name < 'W-015'",
        tenant_id,
    )
    for plan in PLANS:
        assert await _rows(admin, seed["tenant_a"], report, plan) == first, plan


@pytest.mark.parametrize(
    "sql",
    [
        f"{_SELECT} order\n by widget_name desc nulls last",
        f"{_SELECT} ORDER BY widget_name DESC LIMIT 100 OFFSET 0",
        f"{_SELECT} ORDER BY widget_name DESC OFFSET 0 FETCH FIRST 100 ROWS ONLY",
        (
            "WITH w AS (SELECT id, widget_name, status, tenant_id FROM t99.widget"
            " WHERE tenant_id = :tenant_id ORDER BY status LIMIT 100)"
            " SELECT id, widget_name, status FROM w ORDER BY widget_name DESC"
        ),
        (
            f"{_SELECT} AND widget_name < 'W-015' UNION ALL {_SELECT}"
            " AND widget_name >= 'W-015' ORDER BY widget_name DESC"
        ),
        (
            "SELECT DISTINCT ON (widget_name) id, widget_name, 'order by limit' AS status"
            " FROM t99.widget WHERE tenant_id = :tenant_id ORDER BY widget_name DESC"
        ),
    ],
)
async def test_reports_of_other_shapes_keep_their_order(
    seed: dict[str, Any], admin: asyncpg.Connection, report_of: Any, sql: str
) -> None:
    names = await _widgets(admin, seed["tenant_a"]["tenant_id"])
    rows = await _rows(admin, seed["tenant_a"], report_of(sql), "merge")
    assert [row["widget_name"] for row in rows] == list(reversed(names))


async def test_json_columns_do_not_stop_a_report(
    seed: dict[str, Any], admin: asyncpg.Connection, report_of: Any
) -> None:
    """PostgreSQL can't sort ``json``; such a column breaks no tie."""
    await _widgets(admin, seed["tenant_a"]["tenant_id"], 3)
    report = report_of(
        "SELECT id, json_build_object('name', widget_name) AS facts FROM t99.widget"
        " WHERE tenant_id = :tenant_id",
        columns=["id", "facts"],
    )
    assert len(await _rows(admin, seed["tenant_a"], report)) == 3


async def test_the_export_has_the_order_and_the_columns_of_the_report(
    seed: dict[str, Any], admin: asyncpg.Connection, report_of: Any, monkeypatch: Any
) -> None:
    from erp_reporting import service
    from erp_reporting.sources import ReportSource

    names = await _widgets(admin, seed["tenant_a"]["tenant_id"])
    report = report_of(f"{_SELECT} ORDER BY widget_name")

    async def _run(engine: Any, source: Any, params: Any, **_: Any) -> Any:
        async with admin.transaction():
            for method in PLANS["merge"]:
                await admin.execute(f"SET LOCAL enable_{method} = off")
            return await run_report_direct(
                admin,
                source.query,
                params,
                tenant_id=seed["tenant_a"]["tenant_id"],
                user_id=seed["tenant_a"]["user_id"],
            )

    monkeypatch.setattr(service, "_payload_for", _run)
    claimed = type("Claimed", (), {"params": {}, "language": "en"})()
    columns, rows, found = await service.execute_run_payload(
        None, claimed, ReportSource(entity_key=report.entity, definition={}, query=report)
    )
    assert columns == ["id", "widget_name", "status"]
    assert [row["widget_name"] for row in rows] == names
    assert found == len(names)


async def test_another_company_leaves_the_order_alone(
    seed: dict[str, Any], admin: asyncpg.Connection, report_of: Any
) -> None:
    """Records and statistics of another company change the plan, never ids or their order."""
    await _widgets(admin, seed["tenant_a"]["tenant_id"])
    report = report_of(_SELECT)
    before = [row["id"] for row in await _rows(admin, seed["tenant_a"], report)]
    await _widgets(admin, seed["tenant_b"]["tenant_id"], 500)
    await admin.execute("ANALYZE t99.widget")
    after = [row["id"] for row in await _rows(admin, seed["tenant_a"], report)]
    assert after == before
    assert len(after) == 30


async def test_distinct_on_needs_an_order(report_of: Any) -> None:
    with pytest.raises(Exception, match="DISTINCT ON needs an ORDER BY"):
        report_of(
            "SELECT DISTINCT ON (status) id, widget_name, status FROM t99.widget"
            " WHERE tenant_id = :tenant_id"
        )


async def test_the_shipped_run_report_lists_statuses_newest_first(
    seed: dict[str, Any], admin: asyncpg.Connection
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    for status, day in [("done", 1), ("failed", 2), ("done", 3), ("failed", 4)]:
        await admin.execute(
            "INSERT INTO reporting.report_run"
            " (tenant_id, name, entity_key, status, total_rows, created_at, expires_at)"
            " VALUES ($1, $2, 't99.Widget', $3, $4, make_date(2026, 1, $5),"
            " now() + interval '1 day')",
            tenant_id,
            f"run {day}",
            status,
            day,
            day,
        )
    report = reports.load_query_report("reporting.runs_by_status")
    rows = await _rows(admin, seed["tenant_a"], report)
    assert [(row["status"], row["total_rows"]) for row in rows] == [
        ("done", 3),
        ("done", 1),
        ("failed", 4),
        ("failed", 2),
    ]


@pytest.mark.parametrize(
    ("sql", "completed"),
    [
        ("SELECT a FROM t", "SELECT a FROM t ORDER BY 1, 2 "),
        ("SELECT a FROM t ORDER BY a LIMIT 3", "SELECT a FROM t ORDER BY a , 1, 2 LIMIT 3"),
        ("SELECT a FROM t OFFSET 3", "SELECT a FROM t  ORDER BY 1, 2 OFFSET 3"),
        (
            "SELECT count(*) OVER (ORDER BY a), 'order by' AS \"limit\", t.offset AS fetch FROM t",
            "SELECT count(*) OVER (ORDER BY a), 'order by' AS \"limit\", t.offset AS fetch FROM t"
            " ORDER BY 1, 2 ",
        ),
    ],
)
def test_the_order_is_completed_at_the_end_of_the_statement(sql: str, completed: str) -> None:
    assert reports._with_tie_breakers(sql, [1, 2]) == completed
