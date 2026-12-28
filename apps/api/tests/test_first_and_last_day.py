"""9999-12-31, often "until further notice", and 0001-01-01 are days like any other (#564).

The driver sends these two as ``infinity`` and ``-infinity``. A value in ``custom``
is a text, so the SQL that reads it has to give the same.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from isolation_kit import Company, drop_companies, make_company
from made_entities import apply

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
FIRST, PLAIN, LAST = "0001-01-01", "2026-05-01", "9999-12-31"
DAYS = [FIRST, FIRST, FIRST, PLAIN, LAST, LAST, LAST, None]
CONTRACT = "custom.Contract"
CUSTOMER = "crm.Customer"
#: Lists have fast columns for four dates, so the last one is read from ``custom``.
FAST, SLOW = "day_1", "day_5"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def company() -> AsyncIterator[Company]:
    """A company with every day in an entity of its own and in a custom field."""
    admin = await asyncpg.connect(ADMIN_DSN)
    made = await make_company(admin, "days", ["crm", "reporting"])
    try:
        days = [
            {"name": f"day_{number}", "type": "date", "label": f"Day {number}", "in_filter": True}
            for number in range(1, 6)
        ]
        title = {"name": "title", "type": "data", "label": "Title"}
        await apply(made, {"entity": "Contract", "label": "Contract", "fields": [title, *days]})
        field = {"name": "until", "type": "date", "label": "Until", "in_filter": True}
        await made.ok("POST", f"/api/v1/meta/{CUSTOMER}/custom-fields", json=field)
        for number, day in enumerate(DAYS):
            values = {"title": f"R{number}", FAST: day, SLOW: day}
            await made.create(CONTRACT, values)
            await made.create(CUSTOMER, {"customer_name": f"R{number}", "until": day})
        yield made
    finally:
        await drop_companies(admin, [made])
        await admin.close()
        await close_pool()


FIELDS = [(CONTRACT, FAST), (CONTRACT, SLOW), (CUSTOMER, "custom.until")]
WHERE = pytest.mark.parametrize(("entity", "field"), FIELDS)


@WHERE
@pytest.mark.parametrize(
    ("condition", "count"),
    [
        (("=", LAST), 3),
        (("!=", LAST), 4),
        (("<", LAST), 4),
        (("<=", LAST), 7),
        ((">", LAST), 0),
        ((">=", LAST), 3),
        (("=", FIRST), 3),
        (("!=", FIRST), 4),
        (("<", FIRST), 0),
        (("<=", FIRST), 3),
        ((">", FIRST), 4),
        ((">=", FIRST), 7),
        (("in", [FIRST, LAST]), 6),
        (("not_in", [FIRST, LAST]), 1),
        (("between", [PLAIN, LAST]), 4),
        (("between", [FIRST, PLAIN]), 4),
        (("<", PLAIN), 3),
        ((">", PLAIN), 3),
        (("is_null", True), 1),
    ],
)
@pytest.mark.asyncio(loop_scope="module")
async def test_filters(
    company: Company, entity: str, field: str, condition: tuple[str, Any], count: int
) -> None:
    op, value = condition
    params = {"filters": json.dumps({"field": field, "op": op, "value": value})}
    found = await company.ok("GET", f"/api/v1/resource/{entity}", params=params)
    assert len(found["items"]) == count


@pytest.mark.parametrize("field", [FAST, SLOW])
@pytest.mark.parametrize("size", [1, 2, 3])
@pytest.mark.parametrize("direction", ["", "-"])
@pytest.mark.asyncio(loop_scope="module")
async def test_pages(company: Company, field: str, size: int, direction: str) -> None:
    seen: list[dict[str, Any]] = []
    cursor: dict[str, str] = {}
    for _ in range(len(DAYS) + 1):
        params = {"order_by": f"{direction}{field}", "limit": size, **cursor}
        page = await company.ok("GET", f"/api/v1/resource/{CONTRACT}", params=params)
        seen += page["items"]
        if page["next_cursor"] is None:
            break
        cursor = {"cursor": page["next_cursor"]}
    days = [day for day in DAYS if day is not None]
    assert [item[field] for item in seen] == [*sorted(days, reverse=direction == "-"), None]
    assert len({item["id"] for item in seen}) == len(DAYS)


@WHERE
@pytest.mark.asyncio(loop_scope="module")
async def test_reports(company: Company, entity: str, field: str) -> None:
    name = field.removeprefix("custom.")
    grouped = await company.ok(
        "GET",
        f"/api/v1/resource/{entity}/aggregate",
        params={"group_by": name, "measure": "count", "bucket": "year"},
    )
    assert sorted(group["value"] for group in grouped["groups"]) == [1, 1, 3, 3], grouped
    for day in (FIRST, LAST):
        definition = {
            "fields": [name],
            "filters": {"field": field, "op": "=", "value": day},
        }
        report = await company.ok(
            "POST",
            "/api/v1/m/reporting/run/builder",
            json={"entity": entity, "definition": definition},
        )
        assert [row[name] for row in report["rows"]] == [day] * 3
