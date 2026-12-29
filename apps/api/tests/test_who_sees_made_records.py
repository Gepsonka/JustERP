"""Lists by an own field show somebody their own and shared records, and no others (#564, #573).

Such a list is read in parts, the filled values and then the empty ones. The access
rule has to hold in each of them, on every page.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.deps import RequestContext
from isolation_kit import Company, app_as, drop_companies, make_company
from made_entities import apply

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
KEY = "custom.Asset"
#: Lists have fast columns for four dates, so the last one is read from ``custom``.
FAST, SLOW = "day_1", "day_5"
DAYS = ["2026-01-01", "2026-01-02", "2026-01-02", None, None, "9999-12-31", None]
OWNERS_ROLE, NO_ROLE = "Director", "T564 nobody"
#: Whose the records are. The administrator shares some of theirs.
KINDS = ("own", "both", "shared", "hidden")
#: The role of each person, and the kinds of records they reach.
PEOPLE: dict[str, tuple[str, set[str]]] = {
    "own": (OWNERS_ROLE, {"own"}),
    "both": (OWNERS_ROLE, {"both", "shared"}),
    "only shared": (NO_ROLE, {"shared"}),
    "none yet": (OWNERS_ROLE, set()),
}

type World = tuple[dict[str, Company], dict[str, dict[str, str | None]]]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[World]:
    """The people, and for each kind of record the ids with their day."""
    admin = await asyncpg.connect(ADMIN_DSN)
    company = await make_company(admin, "whose", ["reporting"])
    users = {name: uuid4() for name in PEOPLE}
    try:
        await _make_entity(company)
        records: dict[str, dict[str, str | None]] = {kind: {} for kind in KINDS}
        for day in DAYS:
            for kind in KINDS:
                made = await company.create(KEY, {"title": kind, FAST: day, SLOW: day})
                records[kind][made["id"]] = day
        await admin.executemany(
            'insert into core."user" (id) values ($1)', [(user,) for user in users.values()]
        )
        # Who has no role in the company is not let in; what each may do is in their token.
        await admin.execute(
            "insert into core.user_role (tenant_id, user_id, role_id)"
            " select r.tenant_id, person, r.id from core.role r, unnest($2::uuid[]) as person"
            " where r.tenant_id = $1 and r.name = $3",
            company.tenant_id,
            [*users.values()],
            OWNERS_ROLE,
        )
        for kind in ("own", "both"):
            await admin.execute(
                "update core.record set owner_id = $1 where tenant_id = $2 and id = any($3)",
                users[kind],
                company.tenant_id,
                [*records[kind]],
            )
        await admin.executemany(
            "insert into core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
            " values ($1, $2, $3, $4)",
            [
                (company.tenant_id, KEY, record, users[name])
                for record in records["shared"]
                for name in ("both", "only shared")
            ],
        )
        people = {name: _as(company, user, PEOPLE[name][0]) for name, user in users.items()}
        yield people, records
    finally:
        await drop_companies(admin, [company])
        await admin.execute('delete from core."user" where id = any($1)', [*users.values()])
        await admin.close()
        await close_pool()


async def _make_entity(company: Company) -> None:
    title = {"name": "title", "type": "data", "label": "Title"}
    days = [
        {"name": f"day_{number}", "type": "date", "label": f"Day {number}", "in_filter": True}
        for number in range(1, 6)
    ]
    definition = {"entity": "Asset", "label": "Asset", "fields": [title, *days]}
    await apply(company, definition, [{"role": OWNERS_ROLE, "rights": ["read"], "if_owner": True}])


def _as(company: Company, user: UUID, role: str) -> Company:
    context = RequestContext(
        user_id=str(user),
        tenant_id=str(company.tenant_id),
        roles=(role,),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )
    return company.acting(app_as(context))


def _in_order(world: World, name: str, *, descending: bool) -> list[tuple[str, str | None]]:
    """What a person has to see: by day, equal days by id, and the empty ones last."""
    found = [item for kind in PEOPLE[name][1] for item in world[1][kind].items()]
    filled = sorted((item for item in found if item[1] is not None), key=lambda item: item[0])
    filled.sort(key=lambda item: str(item[1]), reverse=descending)
    return filled + sorted(item for item in found if item[1] is None)


EVERY_ORDER = pytest.mark.parametrize("descending", [False, True], ids=["up", "down"])
EVERYBODY = pytest.mark.parametrize("name", PEOPLE)
EACH_FIELD = pytest.mark.parametrize("field", [FAST, SLOW])


@EVERYBODY
@EACH_FIELD
@EVERY_ORDER
@pytest.mark.parametrize("size", [1, 3, 5])
async def test_all_pages_together(
    world: World, name: str, field: str, descending: bool, size: int
) -> None:
    person, expected = world[0][name], _in_order(world, name, descending=descending)
    if name == "none yet":
        assert expected == []
    seen: list[tuple[str, str | None]] = []
    cursor: dict[str, str] = {}
    for _ in range(len(expected) + 1):
        params = {"order_by": f"{'-' if descending else ''}{field}", "limit": size, **cursor}
        page = await person.ok("GET", f"/api/v1/resource/{KEY}", params=params)
        seen += [(item["id"], item[field]) for item in page["items"]]
        if page["next_cursor"] is None:
            break
        cursor = {"cursor": page["next_cursor"]}
    assert seen == expected


@pytest.mark.parametrize("name", ["own", "both", "none yet"])
@EACH_FIELD
@EVERY_ORDER
async def test_a_report(world: World, name: str, field: str, descending: bool) -> None:
    expected = _in_order(world, name, descending=descending)
    sort = f"{'-' if descending else ''}{field}"
    for limit in (2, 6, 100):  # among the filled values, across both parts, and all
        definition = {"fields": ["id", field], "sort": sort, "limit": limit}
        report: dict[str, Any] = await world[0][name].ok(
            "POST",
            "/api/v1/m/reporting/run/builder",
            json={"entity": KEY, "definition": definition},
        )
        assert [(row["id"], row[field]) for row in report["rows"]] == expected[:limit]
        assert report["total_rows"] == len(expected)
