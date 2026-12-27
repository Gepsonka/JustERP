"""The aggregate endpoint keeps the currencies of amounts apart (issue #539)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import asyncpg
import money_world as money
import pytest
import pytest_asyncio
from erp_api.resource import aggregate
from erp_core.db import close_pool
from erp_core.testing import delete_identity_user
from money_world import BILL, LINE, bill
from test_aggregate import ADMIN_DSN, _app_for, _make_member, _request

pytestmark = pytest.mark.db


class Books:
    def __init__(self, member: dict[str, Any], db: asyncpg.Connection) -> None:
        self.tenant_id = member["tenant_id"]
        self.db = db
        self.app = _app_for(member, ("Tenant Admin",))

    async def ask(self, *, entity: str = BILL, **params: Any) -> dict[str, Any]:
        response = await _request(
            self.app, "GET", f"/api/v1/resource/{entity}/aggregate", params=params
        )
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        return answer


@pytest_asyncio.fixture
async def books() -> AsyncIterator[Books]:
    db = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(db, "money", ["Tenant Admin"])
    try:
        await money.create_world(db)
        yield Books(member, db)
    finally:
        await money.drop_world(db)
        for table in ("core.user_role", "core.role", "audit.change_log"):
            await db.execute(f"DELETE FROM {table} WHERE tenant_id = $1", member["tenant_id"])  # noqa: S608
        await db.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
        await db.execute("DELETE FROM core.tenant WHERE id = $1", member["tenant_id"])
        await delete_identity_user(db, member["user_id"])
        await db.close()
        await close_pool()


def _lines(answer: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(group["label"], group["currency"], group["value"]) for group in answer["groups"]]


async def test_a_sum_has_a_value_for_each_currency(books: Books) -> None:
    await money.fill(books.db, books.tenant_id)
    answer = await books.ask(group_by="shop", measure="sum", field="total")
    # B is the largest in forints, C in euros.
    assert _lines(answer) == [
        ("B", "HUF", 90000),
        ("B", None, 3),
        ("C", "HUF", 300),
        ("C", "EUR", 20.25),
        ("A", "HUF", 1500.5),
        ("A", "EUR", 7),
    ]
    assert answer["total"] is None
    assert answer["totals"] == [
        {"currency": "HUF", "value": 91800.5},
        {"currency": "EUR", "value": 27.25},
        {"currency": None, "value": 3},
    ]


async def test_the_limit_counts_groups_and_the_rest_is_added_up_per_currency(books: Books) -> None:
    await money.fill(books.db, books.tenant_id)
    answer = await books.ask(group_by="shop", measure="sum", field="total", limit=1)
    assert _lines(answer) == [
        ("B", "HUF", 90000),
        ("B", None, 3),
        ("Other", "HUF", 1800.5),
        ("Other", "EUR", 27.25),
    ]
    assert [group.get("other", False) for group in answer["groups"]] == [False, False, True, True]


async def test_the_newest_months_come_with_all_their_currencies(books: Books) -> None:
    await money.fill(books.db, books.tenant_id)
    params = {"group_by": "day", "measure": "sum", "field": "total"}
    february = [("Feb 2026", "HUF", 90000), ("Feb 2026", "EUR", 7), ("Feb 2026", None, 3)]
    newest = [*february, ("Mar 2026", "EUR", 20.25)]
    assert _lines(await books.ask(**params, limit=2)) == newest
    everything = [("Jan 2026", "HUF", 1500.5), *newest]
    assert _lines(await books.ask(**params, limit=3)) == everything
    # As without currencies: the documents without a date are last and go first.
    assert _lines(await books.ask(**params, limit=4)) == [*everything, ("Not set", "HUF", 300)]


async def test_one_currency_has_a_total(books: Books) -> None:
    for shop, total in (("A", "5"), ("B", "7"), ("B", None)):
        await bill(books.db, books.tenant_id, shop, total, "HUF")
    answer = await books.ask(group_by="shop", measure="max", field="total")
    assert _lines(answer) == [("B", "HUF", 7), ("A", "HUF", 5)]
    assert answer["total"] == 7
    empty = await books.ask(
        group_by="shop", measure="sum", field="fee", filters='{"field":"shop","op":"=","value":"D"}'
    )
    assert empty == {"groups": [], "total": 0, "totals": []}


async def test_a_row_has_the_currency_of_its_document(books: Books) -> None:
    for code, price in (("HUF", "100"), ("EUR", "2")):
        document = await bill(books.db, books.tenant_id, "A", None, code)
        await money.row(books.db, books.tenant_id, document, "Work", price)
    answer = await books.ask(entity=LINE, group_by="kind", measure="sum", field="price")
    assert sorted(_lines(answer)) == [("Work", "EUR", 2), ("Work", "HUF", 100)]


async def test_other_measures_are_answered_as_before(books: Books) -> None:
    await bill(books.db, books.tenant_id, "A", "5", "HUF", day=date(2026, 1, 1), loose="1")
    for params in ({"measure": "count"}, {"measure": "sum", "field": "loose"}):
        assert await books.ask(group_by="shop", **params) == {
            "groups": [{"key": "A", "label": "A", "value": 1}],
            "total": 1,
        }


async def test_hundreds_of_currencies_are_refused(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    await money.fill(books.db, books.tenant_id)
    monkeypatch.setattr(aggregate, "_MOST_CURRENCIES", 2)
    response = await _request(
        books.app,
        "GET",
        f"/api/v1/resource/{BILL}/aggregate",
        params={"group_by": "shop", "measure": "sum", "field": "total"},
    )
    assert response.status_code == 400
