"""A delivery note line delivers its order line however the id is written (issue #501)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from erp_core.testing import ID_SPELLINGS
from sales_helpers import api_request, app_for
from test_sales_delivery import DELIVERY, ORDER, _cancel, _submit
from test_sales_simultaneous import _deliver, _order

pytestmark = pytest.mark.db


def _note(order: dict[str, Any], warehouse: str, qty: str, line: str) -> dict[str, Any]:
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


async def _create(app: Any, values: dict[str, Any]) -> Any:
    return await api_request(app, "POST", f"/api/v1/resource/{DELIVERY}", json=values)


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
