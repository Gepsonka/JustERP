"""One page out of several ordered ones is the page one query would give (issue #573)."""

from __future__ import annotations

import json
import os
import random
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core.data import analyze
from erp_core.data.pages import EVERYTHING, PagePart, Reached, page_sql, values_sql

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
TENANT = UUID(int=573)
SOURCE = '"pages_item"'
NEWEST = '"modified_at" DESC, "id" ASC'
KINDS = ("a", "b", "c", "D", "é", None)

pytestmark = pytest.mark.db


@pytest.fixture
async def conn() -> AsyncIterator[asyncpg.Connection]:
    """A transaction with 400 rows of the tenant and as many of another."""
    connection = await asyncpg.connect(DSN)
    try:
        await connection.execute(
            "begin; create temp table pages_item (tenant_id uuid not null, id uuid primary key,"
            " kind text, amount int, modified_at timestamptz not null) on commit drop;"
            " create index on pages_item (tenant_id, kind, modified_at desc, id);"
            " create index filled on pages_item (tenant_id, amount, id) where amount is not null"
        )
        chance = random.Random(573)
        await connection.executemany(
            "insert into pages_item values ($1, $2, $3, $4, $5::text::timestamptz)",
            [
                (
                    tenant,
                    uuid4(),
                    chance.choice(KINDS),
                    chance.choice((None, None, 1, 2, 3)),
                    # Few different times, so that ties are common.
                    f"2026-01-{chance.randint(1, 9):02d}",
                )
                for tenant in (TENANT, uuid4())
                for _ in range(400)
            ],
        )
        yield connection
    finally:
        connection.terminate()


def _page(parts: Sequence[PagePart], *, order_sql: str = NEWEST) -> str:
    return page_sql(
        columns='"id", "kind", "amount", "modified_at"',
        source=SOURCE,
        name="pages_item",
        where=['"tenant_id" = $1'],
        reached=Reached(EVERYTHING),
        parts=parts,
        order_sql=order_sql,
        limit="$2",
    )


async def _expected(
    conn: asyncpg.Connection, where: str, *args: Any, order_sql: str = NEWEST
) -> list[UUID]:
    rows = await conn.fetch(
        f"select id from pages_item where tenant_id = $1 and ({where}) order by {order_sql}",  # noqa: S608 fixed text
        TENANT,
        *args,
    )
    return [row["id"] for row in rows]


async def _ids(conn: asyncpg.Connection, sql: str, *args: Any) -> list[UUID]:
    assert analyze(sql).ok
    assert analyze(sql).tenant_params == {1}
    return [row["id"] for row in await conn.fetch(sql, TENANT, *args)]


@pytest.mark.parametrize("limit", [1, 7, 60, 1000])
async def test_the_parts_give_the_page_of_the_whole(conn: asyncpg.Connection, limit: int) -> None:
    shared = [row["id"] for row in await conn.fetch("select id from pages_item limit 90")]
    sql = _page(
        [
            PagePart('"kind" = $3'),
            PagePart('"kind" = $4'),
            PagePart('"id" = any($5::uuid[]) and ("kind" in ($3, $4)) is not true'),
        ]
    )
    expected = await _expected(conn, "kind in ($2, $3) or id = any($4::uuid[])", "a", "D", shared)
    assert await _ids(conn, sql, limit, "a", "D", shared) == expected[:limit]


def test_nobody_leaves_out_who_may_see_the_list() -> None:
    """Neither with parts for the order nor by forgetting it."""
    page: dict[str, Any] = {
        "columns": "*",
        "source": SOURCE,
        "name": "i",
        "order_sql": NEWEST,
        "limit": "$2",
    }
    where = ['"tenant_id" = $1']
    by_order = (PagePart('"amount" is not null'), PagePart('"amount" is null', only_if_room=True))
    for parts in ((), by_order[:1], by_order):
        sql = page_sql(**page, where=where, reached=Reached('"kind" = $3'), parts=parts)
        assert sql.count('"kind" = $3') == sql.count("FROM " + SOURCE) == max(len(parts), 1)
    in_parts = Reached('"kind" = $3', (PagePart('"id" = $4'), PagePart('"id" = $5')))
    assert page_sql(**page, where=where, reached=in_parts).count('"kind" = $3') == 2
    with pytest.raises(ValueError, match="divided"):
        page_sql(**page, where=where, reached=in_parts, parts=by_order)
    with pytest.raises(TypeError, match="reached"):
        page_sql(**page, where=where, parts=by_order)


def test_that_somebody_sees_everything_has_to_be_said() -> None:
    with pytest.raises(ValueError, match="who may see the list"):
        Reached(None)
    with pytest.raises(ValueError, match="who may see the list"):
        replace(Reached(None, (PagePart('"id" = $3'),)), parts=())


async def test_an_or_gets_around_no_other_condition(conn: asyncpg.Connection) -> None:
    """Not around who may see the list, nor around the tenant (issue #573)."""
    anything = "\"kind\" = 'a' OR TRUE"
    mine = "\"kind\" = 'a' OR \"kind\" = 'b'"
    where, order = '"tenant_id" = $1', '"id" ASC'
    expected = set(await _expected(conn, mine))
    filled = (PagePart(f'"amount" IS NOT NULL AND ({anything})'), PagePart('"amount" IS NULL'))
    pages: list[tuple[list[str], Reached, tuple[PagePart, ...]]] = [
        ([where, anything], Reached(mine), ()),
        ([where, anything], Reached(None, (PagePart(mine),)), ()),
        ([where], Reached(None, (PagePart(f'({mine}) AND "amount" = 1'), PagePart(mine))), ()),
        ([where], Reached(mine, (PagePart(anything),)), ()),
        ([where], Reached(mine), (PagePart(anything),)),
        ([where], Reached(mine), (*filled[:1], PagePart(anything, only_if_room=True))),
    ]
    for conditions, reached, parts in pages:
        sql = page_sql(
            columns='"id"',
            source=SOURCE,
            name="pages_item",
            where=conditions,
            reached=reached,
            parts=parts,
            order_sql=order,
            limit="$2",
        )
        assert set(await _ids(conn, sql, 2000)) == expected, sql


@pytest.mark.parametrize("limit", [1, 7, 60, 1000])
async def test_a_page_for_each_value_found(conn: asyncpg.Connection, limit: int) -> None:
    found = values_sql(column='"kind"', source=SOURCE, where='"tenant_id" = $1')
    assert {row["value"] for row in await conn.fetch(found, TENANT)} == set(KINDS) - {None}
    found = values_sql(
        column='"kind"', source=SOURCE, where='"tenant_id" = $1', wanted='"value" <> $3'
    )
    each = PagePart('"kind" = "each"."value"', each=found)
    assert (
        await _ids(conn, _page([each]), limit, "a")
        == (await _expected(conn, "kind <> $2", "a"))[:limit]
    )


async def test_no_values_and_no_rows(conn: asyncpg.Connection) -> None:
    await conn.execute("delete from pages_item")
    found = values_sql(column='"kind"', source=SOURCE, where='"tenant_id" = $1')
    assert await conn.fetch(found, TENANT) == []
    assert await _ids(conn, _page([PagePart('"kind" = "each"."value"', each=found)]), 5) == []


@pytest.mark.parametrize("limit", [1, 200, 300, 1000])
async def test_filled_values_first_then_the_empty_ones(
    conn: asyncpg.Connection, limit: int
) -> None:
    order = '"amount" DESC NULLS LAST, "id" ASC'
    parts = [
        PagePart('"amount" is not null', '"amount" DESC, "id" ASC'),
        PagePart('"amount" is null and "kind" is not null', '"id" ASC', only_if_room=True),
        PagePart('"amount" is null and "kind" is null', '"id" ASC', only_if_room=True),
    ]
    order_of_all = '"amount" DESC NULLS LAST, "amount" IS NULL AND "kind" IS NULL, "id" ASC'
    ids = await _ids(conn, _page(parts[:1], order_sql=order), limit)
    assert ids == (await _expected(conn, "amount is not null", order_sql=order))[:limit]
    ids = await _ids(conn, _page(parts, order_sql=order), limit)
    assert set(ids) == set((await _expected(conn, "true", order_sql=order_of_all))[:limit])


@pytest.mark.parametrize(("limit", "loops"), [(20, 0), (399, 1)])
async def test_a_part_after_a_full_page_is_never_read(
    conn: asyncpg.Connection, limit: int, loops: int
) -> None:
    sql = _page(
        [
            PagePart('"amount" is not null', '"amount" ASC, "id" ASC'),
            PagePart('"amount" is null', '"id" ASC', only_if_room=True),
        ],
        order_sql='"amount" ASC NULLS LAST, "id" ASC',
    )
    plan = await conn.fetchval(f"explain (analyze, format json) {sql}", TENANT, limit)
    [empty] = [step for step in _reads(json.loads(plan)[0]["Plan"]) if _is_the_empty_part(step)]
    assert empty["Actual Loops"] == loops


async def test_each_part_uses_its_index(conn: asyncpg.Connection) -> None:
    found = values_sql(
        column='"kind"', source=SOURCE, where='"tenant_id" = $1', wanted='"value" <> $3'
    )
    sql = _page([PagePart('"kind" = $3'), PagePart('"kind" = "each"."value"', each=found)])
    for method in ("seqscan", "bitmapscan"):
        await conn.execute(f"set local enable_{method} = off")
    plan = await conn.fetchval(f"explain (analyze, format json) {sql}", TENANT, 5, "a")
    reads = list(_reads(json.loads(plan)[0]["Plan"]))
    # The part, the first value, the next ones, and the page of each: none reads
    # more than the page asks for, so nothing is read of the unwanted value.
    assert {step["Index Name"] for step in reads} == {
        "pages_item_tenant_id_kind_modified_at_id_idx"
    }
    assert len(reads) == 4
    assert max(step["Actual Rows"] for step in reads) <= 5
    assert [step["Actual Loops"] for step in reads] == [1, 1, 5, 4]


def _reads(step: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if "Relation Name" in step:
        yield step
    for child in step.get("Plans", []):
        yield from _reads(child)


def _is_the_empty_part(step: dict[str, Any]) -> bool:
    return "amount IS NULL" in step.get("Filter", "") + step.get("Index Cond", "")
