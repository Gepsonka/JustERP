"""A delivery note line names a line of its order, however the id is written (issue #501)."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core.testing import ID_SPELLINGS
from sales_helpers import ADMIN_DSN, api_request, app_for
from test_sales_delivery import (
    DELIVERY,
    ORDER,
    _cancel,
    _order_for,
    _seed_customer,
    _seed_item,
    _submit,
)
from test_sales_simultaneous import _deliver, _order

pytestmark = pytest.mark.db

REFUSED = "This is not a line of the linked document, or you do not have access to it."
REFUSED_HU = "Ez nem a kapcsolt bizonylat sora, vagy Önnek nincs hozzáférése."


def _note(order: dict[str, Any], warehouse: str, qty: str, line: str | None) -> dict[str, Any]:
    """A delivery note written by hand."""
    return {
        "customer": order["customer"],
        "sales_order": order["id"],
        "posting_date": "2026-03-06",
        "warehouse": warehouse,
        "lines": [
            {
                "item": order["lines"][0]["item"],
                "qty": qty,
                "rate": order["lines"][0]["rate"],
                "sales_order_line": line,
            }
        ],
    }


async def _create(app: Any, values: dict[str, Any], language: str = "en") -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{DELIVERY}",
        json=values,
        headers={"Accept-Language": language},
    )


async def _change(app: Any, note: dict[str, Any], **values: Any) -> Any:
    return await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{DELIVERY}/{note['id']}",
        json={"version": note["version"], **values},
    )


def _row(note: dict[str, Any]) -> dict[str, Any]:
    """The note's first row with what a client may write."""
    row = note["lines"][0]
    return {name: row[name] for name in ("id", "item", "qty", "rate", "sales_order_line")}


async def _another_order(app: Any) -> dict[str, Any]:
    customer, item = await _seed_customer(app), await _seed_item(app, "SIM-X")
    return await _order_for(app, customer["id"], item["id"], "10")


async def _hide(order: dict[str, Any]) -> None:
    """Take the order away from everybody, as deleting it does."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE sales.sales_order SET deleted_at = now() WHERE id = $1", UUID(order["id"])
        )
    finally:
        await admin.close()


async def _status(app: Any, order: dict[str, Any]) -> str:
    read = await api_request(app, "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    return str(read.json()["status"])


@pytest.mark.parametrize("spell", ID_SPELLINGS.values(), ids=ID_SPELLINGS)
async def test_a_line_is_delivered_once(
    sales_tenants: dict[str, Any], spell: Callable[[str], str]
) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    line = order["lines"][0]["id"]

    typed = await _create(app, _note(order, warehouse, "6", spell(line)))
    assert typed.status_code == 201, typed.text
    delivered = await _submit(app, DELIVERY, typed.json()["id"], typed.json()["version"])
    assert delivered.status_code == 200, delivered.text

    # Only the rest is offered.
    rest = await _deliver(app, order, warehouse)
    assert rest.status_code == 201, rest.text
    assert [Decimal(row["qty"]) for row in rest.json()["lines"]] == [4]

    # The order closes with the last piece and opens again when one goes back.
    last = await _submit(app, DELIVERY, rest.json()["id"], rest.json()["version"])
    assert last.status_code == 200, last.text
    assert await _status(app, order) == "Completed"
    too_much = (await _create(app, _note(order, warehouse, "1", spell(line)))).json()
    refused = await _submit(app, DELIVERY, too_much["id"], too_much["version"])
    assert refused.status_code == 400, refused.text
    back = await _cancel(app, DELIVERY, typed.json()["id"], delivered.json()["version"])
    assert back.status_code == 200, back.text
    assert await _status(app, order) == "To Deliver"
    assert typed.json()["lines"][0]["sales_order_line"] == line


async def test_every_line_that_is_not_the_orders_is_refused_alike(
    sales_tenants: dict[str, Any],
) -> None:
    """Whether the line exists somewhere else is not told."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    foreign = await _another_order(app_for(sales_tenants["other"], ("Tenant Admin",)))
    lines = {
        "another order": (await _another_order(app))["lines"][0]["id"],
        "another tenant": foreign["lines"][0]["id"],
        "no line": order["id"],
        "nowhere": str(uuid4()),
    }
    answers = {}
    for where, line in lines.items():
        note = _note(order, warehouse, "1", order["lines"][0]["id"])
        note["lines"].append({**note["lines"][0], "sales_order_line": line})
        response = await _create(app, note)
        assert response.status_code == 400, (where, response.text)
        answers[where] = response.json()

    problem = {"field": "lines[1].sales_order_line", "code": "not_a_linked_line"}
    assert answers["nowhere"]["errors"] == [{**problem, "message": REFUSED}]
    assert answers["nowhere"]["detail"] == REFUSED
    assert all(answer == answers["nowhere"] for answer in answers.values())

    in_hungarian = await _create(app, note, "hu")
    assert in_hungarian.json()["errors"] == [{**problem, "message": REFUSED_HU}]


@pytest.mark.parametrize(
    ("language", "message"),
    [("en", "This value is not valid."), ("hu", "Ez az érték nem érvényes.")],
)
async def test_what_is_no_id_is_refused_at_the_field(
    sales_tenants: dict[str, Any], language: str, message: str
) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)

    refused = await _create(app, _note(order, warehouse, "1", "abc"), language)

    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"] == [
        {"field": "lines[0].sales_order_line", "code": "invalid", "message": message}
    ]


async def test_an_update_checks_what_it_links(sales_tenants: dict[str, Any]) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    other = await _another_order(app)
    created = await _create(app, _note(order, warehouse, "1", order["lines"][0]["id"]))
    note = created.json()
    row = _row(note)
    foreign = other["lines"][0]["id"]

    # Another line in the row, another line in a new row, another order without its rows.
    for change, field in (
        ({"lines": [{**row, "sales_order_line": foreign}]}, "lines[0].sales_order_line"),
        (
            {"lines": [row, {"item": row["item"], "qty": "1", "sales_order_line": foreign}]},
            "lines[1].sales_order_line",
        ),
        ({"sales_order": other["id"]}, "lines[0].sales_order_line"),
        ({"sales_order": other["id"], "lines": [row]}, "lines[0].sales_order_line"),
    ):
        refused = await _change(app, note, **change)
        assert refused.status_code == 400, refused.text
        assert [problem["field"] for problem in refused.json()["errors"]] == [field]

    # The order and its line together.
    moved = await _change(
        app, note, sales_order=other["id"], lines=[{**row, "sales_order_line": foreign.upper()}]
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["lines"][0]["sales_order_line"] == foreign


async def test_an_update_leaves_alone_what_is_linked_already(
    sales_tenants: dict[str, Any],
) -> None:
    """The order may be out of reach by now; the note can still be edited."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    line = order["lines"][0]["id"]
    note = (await _create(app, _note(order, warehouse, "1", line))).json()
    await _hide(order)

    row = {**_row(note), "qty": "2", "sales_order_line": line.upper()}
    edited = await _change(app, note, lines=[row])
    assert edited.status_code == 200, edited.text
    assert (await _create(app, _note(order, warehouse, "1", line))).status_code == 400


async def test_null_is_no_order_line_and_a_blank_is_refused(
    sales_tenants: dict[str, Any],
) -> None:
    """Like every link (issue #449)."""
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)

    created = await _create(app, _note(order, warehouse, "1", None))
    blank = await _create(app, _note(order, warehouse, "1", " "))

    assert created.status_code == 201, created.text
    assert created.json()["lines"][0]["sales_order_line"] is None
    assert blank.status_code == 400, blank.text
    assert [problem["field"] for problem in blank.json()["errors"]] == ["lines[0].sales_order_line"]


async def test_lists_find_the_line_by_any_spelling(sales_tenants: dict[str, Any]) -> None:
    app = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    order, warehouse = await _order(app)
    line = order["lines"][0]["id"]
    note = (await _create(app, _note(order, warehouse, "1", line))).json()

    found = await api_request(
        app,
        "GET",
        f"/api/v1/resource/{DELIVERY}Line",
        params={
            "filters": json.dumps({"field": "sales_order_line", "op": "=", "value": line.upper()})
        },
    )

    assert found.status_code == 200, found.text
    assert [row["id"] for row in found.json()["items"]] == [note["lines"][0]["id"]]
