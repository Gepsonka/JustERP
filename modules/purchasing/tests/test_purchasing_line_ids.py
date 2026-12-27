"""A receipt line receives its order line however the id is written (issues #495, #501)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from erp_core.testing import ID_SPELLINGS
from purchasing_helpers import api_request, app_for
from test_purchasing_flow import ORDER, RECEIPT, _transition
from test_purchasing_simultaneous import ROLES, _order, _receive

pytestmark = pytest.mark.db


def _receipt(order: dict[str, Any], warehouse: str, qty: str, line: str) -> dict[str, Any]:
    """A receipt written by hand."""
    return {
        "supplier": order["supplier"],
        "purchase_order": order["id"],
        "posting_date": "2026-03-06",
        "warehouse": warehouse,
        "lines": [
            {"item": order["lines"][0]["item"], "qty": qty, "purchase_order_line": line},
        ],
    }


async def _create(app: Any, values: dict[str, Any]) -> Any:
    return await api_request(app, "POST", f"/api/v1/resource/{RECEIPT}", json=values)


async def _read(app: Any, entity: str, document_id: str) -> dict[str, Any]:
    response = await api_request(app, "GET", f"/api/v1/resource/{entity}/{document_id}")
    assert response.status_code == 200, response.text
    document: dict[str, Any] = response.json()
    return document


@pytest.mark.parametrize("spell", ID_SPELLINGS.values(), ids=ID_SPELLINGS)
async def test_a_line_is_received_once(
    purchasing_tenants: dict[str, Any], spell: Callable[[str], str]
) -> None:
    app = app_for(purchasing_tenants["users"]["manager"], ROLES)
    order, warehouse = await _order(app)
    line = order["lines"][0]["id"]

    typed = await _create(app, _receipt(order, warehouse, "6", spell(line)))
    assert typed.status_code == 201, typed.text
    received = await _transition(app, RECEIPT, typed.json()["id"], "submit", 1)
    assert received.status_code == 200, received.text

    # Only the rest is offered, and only the rest can be received.
    rest = await _receive(app, order, warehouse)
    assert rest.status_code == 201, rest.text
    draft = await _read(app, RECEIPT, rest.json()["receipt"]["id"])
    assert [Decimal(row["qty"]) for row in draft["lines"]] == [4]
    too_much = (await _create(app, _receipt(order, warehouse, "5", spell(line)))).json()
    refused = await _transition(app, RECEIPT, too_much["id"], "submit", 1)
    assert refused.status_code == 400, refused.text

    # The order closes with the last piece and opens again when one goes back.
    assert (await _transition(app, RECEIPT, draft["id"], "submit", 1)).status_code == 200
    assert (await _read(app, ORDER, order["id"]))["status"] == "Completed"
    back = await _transition(app, RECEIPT, typed.json()["id"], "cancel", received.json()["version"])
    assert back.status_code == 200, back.text
    assert (await _read(app, ORDER, order["id"]))["status"] == "To Receive"
    assert typed.json()["lines"][0]["purchase_order_line"] == line
