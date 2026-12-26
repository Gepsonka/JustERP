"""Billing a delivery or receipt without the right to read its order (issue #501).

The invoice then names no order: neither the document nor its lines give an id
away. What it bills counts against the order all the same.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.permissions import RIGHTS
from invoicing_helpers import api_request, app_for, connect_admin, create_doc, submit_doc
from test_invoicing_line_ids import PURCHASE_ROLES, _make
from test_invoicing_overbilling import (
    PURCHASE_INVOICE,
    PURCHASE_ORDER,
    SALES_INVOICE,
    SALES_ORDER,
    _delivery,
    _purchase_masters,
    _purchase_order,
    _receipt,
    _sales_masters,
    _sales_order,
)

pytestmark = pytest.mark.db

#: Roles of somebody who invoices, and the one that lets them read the sources.
BILLER = {"sales": "Sales Manager", "purchasing": "Purchase Manager"}

type Hide = Callable[..., Awaitable[None]]


@pytest_asyncio.fixture
async def hide(invoicing_tenants: dict[str, Any]) -> AsyncIterator[Hide]:
    """Take the rights on the given entities away from a role, as an administrator can.

    With ``own`` the role keeps them for the documents its people made.
    """
    admin = await connect_admin()
    tenant_id = invoicing_tenants["tenant_id"]

    async def _hide(role: str, *entities: str, own: bool = False) -> None:
        for entity in entities:
            kind, rule = (
                (
                    "record_rule",
                    {
                        "roles": [role],
                        "filter": {"field": "owner_id", "op": "=", "value": "$user.id"},
                    },
                )
                if own
                else (
                    "permission_rule",
                    {"role": role, "permlevel": 0, **dict.fromkeys(RIGHTS, False)},
                )
            )
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, $3, $4::jsonb)",
                tenant_id,
                entity,
                kind,
                json.dumps({"entity": entity, **rule}),
            )
        invalidate_all_cached()

    try:
        yield _hide
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        invalidate_all_cached()
        await admin.close()


async def _invoice(app: Any, entity: str, made: Any) -> dict[str, Any]:
    assert made.status_code == 201, made.text
    path = f"/api/v1/resource/{entity}/{made.json()['invoice']['id']}"
    read = await api_request(app, "GET", path)
    assert read.status_code == 200, read.text
    document: dict[str, Any] = read.json()
    return document


async def _bills_the_rest(
    owner: Any, biller: Any, *, order: dict[str, Any], source: dict[str, Any], names: dict[str, str]
) -> dict[str, Any]:
    """``biller`` invoices 6 of 10 from ``source``; ``owner`` gets the other 4 from the order."""
    entity = names["entity"]
    line = {"line": source["lines"][0]["id"], "qty": "6"}
    made = await _make(biller, names["source"], source["id"], lines=[line])
    invoice = await _invoice(biller, entity, made)
    assert invoice[names["header"]] == source["id"]
    assert invoice["lines"][0][names["line"]] == source["lines"][0]["id"]

    rest = await _invoice(owner, entity, await _make(owner, names["orders"], order["id"]))
    assert [Decimal(row["qty"]) for row in rest["lines"]] == [4]
    for route, document in ((names["orders"], order), (names["source"], source)):
        assert (await _make(owner, route, document["id"])).status_code == 409
    for app, draft in ((biller, invoice), (owner, rest)):
        submitted = await submit_doc(app, entity, draft)
        assert submitted.status_code == 200, submitted.text
    after = await api_request(biller, "GET", f"/api/v1/resource/{entity}/{invoice['id']}")
    billed: dict[str, Any] = after.json()
    return billed


SALES = {
    "entity": SALES_INVOICE,
    "orders": "sales-orders",
    "source": "delivery-notes",
    "header": "delivery_note",
    "line": "delivery_note_line",
}
PURCHASE = {
    "entity": PURCHASE_INVOICE,
    "orders": "purchase-orders",
    "source": "purchase-receipts",
    "header": "purchase_receipt",
    "line": "purchase_receipt_line",
}


@pytest.mark.parametrize(
    ("hidden", "header", "line"),
    [
        ((), True, True),
        (("sales.SalesOrder",), False, False),
        (("sales.SalesOrder", "sales.SalesOrderLine"), False, False),
        (("sales.SalesOrderLine",), True, False),
    ],
    ids=["readable", "order", "order-and-lines", "lines"],
)
async def test_invoicing_a_delivery(
    sales_tenant: dict[str, Any], hide: Hide, hidden: tuple[str, ...], header: bool, line: bool
) -> None:
    owner = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(owner)
    order = await _sales_order(owner, masters, qty="10")
    note = await _delivery(owner, masters, order)
    await hide(BILLER["sales"], *hidden)
    biller = app_for(sales_tenant["users"]["manager"], ("Invoicing Manager", BILLER["sales"]))

    invoice = await _bills_the_rest(owner, biller, order=order, source=note, names=SALES)

    assert invoice["sales_order"] == (order["id"] if header else None)
    assert invoice["lines"][0]["sales_order_line"] == (order["lines"][0]["id"] if line else None)
    assert (order["id"] in json.dumps(invoice)) is header


async def test_an_order_of_somebody_else(sales_tenant: dict[str, Any], hide: Hide) -> None:
    """The role may read orders, but only its own."""
    owner = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(owner)
    order = await _sales_order(owner, masters, qty="10")
    note = await _delivery(owner, masters, order)
    await hide(BILLER["sales"], "sales.SalesOrder", own=True)
    biller = app_for(sales_tenant["users"]["manager"], ("Invoicing Manager", BILLER["sales"]))
    listed = await api_request(biller, "GET", "/api/v1/resource/sales.SalesOrder")
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []

    invoice = await _bills_the_rest(owner, biller, order=order, source=note, names=SALES)

    assert order["id"] not in json.dumps(invoice)
    assert order["lines"][0]["id"] not in json.dumps(invoice)


@pytest.mark.parametrize("hidden", [False, True], ids=["readable", "hidden"])
async def test_invoicing_a_receipt(
    purchasing_tenant: dict[str, Any], hide: Hide, hidden: bool
) -> None:
    owner = app_for(purchasing_tenant["users"]["admin"], PURCHASE_ROLES)
    masters = await _purchase_masters(owner)
    order = await _purchase_order(owner, masters, qty="10")
    receipt = await _receipt(owner, masters, order)
    if hidden:
        await hide(BILLER["purchasing"], "purchasing.PurchaseOrder", "purchasing.PurchaseOrderLine")
    biller = app_for(
        purchasing_tenant["users"]["manager"], ("Invoicing Manager", BILLER["purchasing"])
    )

    invoice = await _bills_the_rest(owner, biller, order=order, source=receipt, names=PURCHASE)

    named = (invoice["purchase_order"], invoice["lines"][0]["purchase_order_line"])
    assert named == ((None, None) if hidden else (order["id"], order["lines"][0]["id"]))
    assert (order["id"] in json.dumps(invoice)) is not hidden


async def _refused_alike(biller: Any, entity: str, party: str, header: str, draft: str) -> None:
    """Submitting answers the same for a draft the biller may not see and for no document."""
    answers = []
    for source in (draft, str(uuid4())):
        invoice = await create_doc(
            biller,
            entity,
            {
                party: "ACME",
                "posting_date": "2026-02-10",
                header: source,
                "lines": [{"item": "Work", "qty": "1", "rate": "50"}],
            },
        )
        refused = await submit_doc(biller, entity, invoice)
        answers.append((refused.status_code, refused.json()["detail"], refused.json()["errors"]))
    assert answers[0] == answers[1]
    assert answers[0][0] == 400
    assert "unknown or not submitted" in answers[0][1]


async def test_submit_does_not_tell_that_a_sales_draft_exists(sales_tenant: dict[str, Any]) -> None:
    owner = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    biller = app_for(sales_tenant["users"]["manager"], ("Invoicing Manager",))
    masters = await _sales_masters(owner)
    order = await _sales_order(owner, masters)
    note = await api_request(
        owner,
        "POST",
        f"/api/v1/sales/orders/{order['id']}/make-delivery",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert note.status_code == 201, note.text
    line = {"item": masters["item"]["id"], "qty": "1", "rate": "50"}
    draft = await create_doc(
        owner,
        SALES_ORDER,
        {"customer": masters["customer"]["id"], "order_date": "2026-02-01", "lines": [line]},
    )

    await _refused_alike(biller, SALES_INVOICE, "customer", "sales_order", draft["id"])
    await _refused_alike(biller, SALES_INVOICE, "customer", "delivery_note", note.json()["id"])


async def test_submit_does_not_tell_that_a_purchase_draft_exists(
    purchasing_tenant: dict[str, Any],
) -> None:
    owner = app_for(purchasing_tenant["users"]["admin"], PURCHASE_ROLES)
    biller = app_for(purchasing_tenant["users"]["manager"], ("Invoicing Manager",))
    masters = await _purchase_masters(owner)
    order = await _purchase_order(owner, masters)
    receipt = await api_request(
        owner,
        "POST",
        f"/api/v1/purchasing/orders/{order['id']}/make-receipt",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert receipt.status_code == 201, receipt.text
    line = {"item": masters["item"]["id"], "qty": "1", "rate": "30"}
    draft = await create_doc(
        owner,
        PURCHASE_ORDER,
        {"supplier": masters["supplier"]["id"], "order_date": "2026-02-01", "lines": [line]},
    )
    made = receipt.json()["receipt"]["id"]

    await _refused_alike(biller, PURCHASE_INVOICE, "supplier", "purchase_order", draft["id"])
    await _refused_alike(biller, PURCHASE_INVOICE, "supplier", "purchase_receipt", made)
