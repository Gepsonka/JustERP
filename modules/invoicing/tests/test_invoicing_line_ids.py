"""An invoice line bills its source line however the id is written (issue #501)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from erp_core.testing import ID_SPELLINGS
from invoicing_helpers import api_request, app_for, submit_doc
from test_invoicing_overbilling import (
    PURCHASE_INVOICE,
    SALES_INVOICE,
    _delivery,
    _purchase_invoice,
    _purchase_masters,
    _purchase_order,
    _receipt,
    _sales_invoice,
    _sales_masters,
    _sales_order,
)

pytestmark = pytest.mark.db

PURCHASE_ROLES = ("Tenant Admin", "Purchase User", "Purchase Manager", "Director")

spelled = pytest.mark.parametrize("spell", ID_SPELLINGS.values(), ids=ID_SPELLINGS)


async def _make(app: Any, source: str, source_id: str, **body: Any) -> Any:
    return await api_request(
        app, "POST", f"/api/v1/invoicing/{source}/{source_id}/make-invoice", json=body
    )


@spelled
@pytest.mark.parametrize("level", ["order", "document"])
async def test_a_sales_line_is_billed_once(
    sales_tenant: dict[str, Any], spell: Callable[[str], str], level: str
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    note = await _delivery(app, masters, order)
    header, line = (
        ({"sales_order": spell(order["id"])}, {"sales_order_line": spell(order["lines"][0]["id"])})
        if level == "order"
        else (
            {"delivery_note": spell(note["id"])},
            {"delivery_note_line": spell(note["lines"][0]["id"])},
        )
    )

    typed = await _sales_invoice(app, masters, qty="6", header=header, line=line)

    made = await _make(app, "delivery-notes", note["id"])
    assert made.status_code == 201, made.text
    draft = await api_request(
        app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{made.json()['invoice']['id']}"
    )
    assert [Decimal(row["qty"]) for row in draft.json()["lines"]] == [4]
    assert (await _make(app, "sales-orders", order["id"])).status_code == 409
    for invoice in (typed, draft.json()):
        submitted = await submit_doc(app, SALES_INVOICE, invoice)
        assert submitted.status_code == 200, submitted.text
    (field, _), (header_field, _) = [*line.items(), *header.items()]
    source = order if level == "order" else note
    assert typed["lines"][0][field] == source["lines"][0]["id"]
    assert typed[header_field] == source["id"]


@spelled
@pytest.mark.parametrize("level", ["order", "document"])
async def test_a_purchase_line_is_billed_once(
    purchasing_tenant: dict[str, Any], spell: Callable[[str], str], level: str
) -> None:
    app = app_for(purchasing_tenant["users"]["admin"], PURCHASE_ROLES)
    masters = await _purchase_masters(app)
    order = await _purchase_order(app, masters, qty="10")
    receipt = await _receipt(app, masters, order)
    header, line = (
        (
            {"purchase_order": spell(order["id"])},
            {"purchase_order_line": spell(order["lines"][0]["id"])},
        )
        if level == "order"
        else (
            {"purchase_receipt": spell(receipt["id"])},
            {"purchase_receipt_line": spell(receipt["lines"][0]["id"])},
        )
    )

    typed = await _purchase_invoice(app, masters, qty="6", header=header, line=line)

    made = await _make(app, "purchase-receipts", receipt["id"])
    assert made.status_code == 201, made.text
    draft = await api_request(
        app, "GET", f"/api/v1/resource/{PURCHASE_INVOICE}/{made.json()['invoice']['id']}"
    )
    assert [Decimal(row["qty"]) for row in draft.json()["lines"]] == [4]
    assert (await _make(app, "purchase-orders", order["id"])).status_code == 409
    for invoice in (typed, draft.json()):
        submitted = await submit_doc(app, PURCHASE_INVOICE, invoice)
        assert submitted.status_code == 200, submitted.text


async def test_a_broken_link_cannot_block_its_order(sales_tenant: dict[str, Any]) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")

    typed = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES_INVOICE}",
        json={
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "sales_order": order["id"],
            "lines": [
                {
                    "item": "OB widget",
                    "qty": "1",
                    "rate": "50",
                    "sales_order_line": order["lines"][0]["id"],
                    "delivery_note_line": "abc",
                }
            ],
        },
    )
    made = await _make(app, "sales-orders", order["id"])

    assert typed.status_code == 400, typed.text
    assert [problem["field"] for problem in typed.json()["errors"]] == [
        "lines[0].delivery_note_line"
    ]
    assert made.status_code == 201, made.text
