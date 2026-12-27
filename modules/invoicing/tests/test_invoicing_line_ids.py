"""An invoice line bills its source line however the id is written (issue #501)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import ID_SPELLINGS, clear_module_enabled_cache, hold_rows
from invoicing_helpers import (
    admin_dsn,
    api_request,
    app_for,
    connect_admin,
    create_doc,
    patch_doc,
    submit_doc,
)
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


HOLD_ORDER_LINES = "SELECT id FROM sales.sales_order_line WHERE id = $1 FOR UPDATE"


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


def _typed(line: str, qty: str = "6", **header: Any) -> dict[str, Any]:
    """An invoice written by hand for an order line."""
    return {
        "customer": "ACME",
        "posting_date": "2026-02-10",
        "lines": [{"item": "OB widget", "qty": qty, "rate": "50", "sales_order_line": line}],
        **header,
    }


async def _post(app: Any, values: dict[str, Any]) -> Any:
    return await api_request(app, "POST", f"/api/v1/resource/{SALES_INVOICE}", json=values)


async def test_two_spellings_at_once_bill_the_line_once(sales_tenant: dict[str, Any]) -> None:
    """Whoever comes second waits for the first and sees what it billed."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    line = order["lines"][0]["id"]

    async with hold_rows(admin_dsn(), HOLD_ORDER_LINES, UUID(line)) as queue:
        typed = asyncio.create_task(_post(app, _typed(line.upper(), sales_order=order["id"])))
        await queue.waiting(1)
        made = asyncio.create_task(_make(app, "sales-orders", order["id"]))
        await queue.waiting(2)
    first, second = await asyncio.wait_for(asyncio.gather(typed, made), timeout=30)

    assert (first.status_code, second.status_code) == (201, 201), (first.text, second.text)
    rest = await api_request(
        app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{second.json()['invoice']['id']}"
    )
    assert [Decimal(row["qty"]) for row in rest.json()["lines"]] == [4]


async def test_two_spellings_submitted_at_once(sales_tenant: dict[str, Any]) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    line = order["lines"][0]["id"]
    drafts = [
        await create_doc(app, SALES_INVOICE, _typed(spell(line), sales_order=order["id"]))
        for spell in (ID_SPELLINGS["capitals"], ID_SPELLINGS["no-dashes"])
    ]

    async with hold_rows(admin_dsn(), HOLD_ORDER_LINES, UUID(line)) as queue:
        sent = asyncio.gather(*(submit_doc(app, SALES_INVOICE, draft) for draft in drafts))
        await queue.waiting(2)
    responses = await asyncio.wait_for(sent, timeout=30)

    # Drafts count as well, so neither of two drafts for 6 of 10 goes through.
    assert [response.status_code for response in responses] == [400, 400]
    assert all("over-bills" in response.text for response in responses)


async def test_a_hidden_order_is_not_given_away(sales_tenant: dict[str, Any]) -> None:
    """Without a linked order as well: its line is refused like one that does not exist."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    line = order["lines"][0]["id"]
    draft = await create_doc(app, SALES_INVOICE, _typed(line))
    mine = await create_doc(app, "crm.Customer", {"customer_name": "Only this one"})
    clerk = sales_tenant["users"]["clerk"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
            " VALUES ($1, $2, 'crm.Customer', $3)",
            clerk["tenant_id"],
            clerk["user_id"],
            mine["id"],
        )
    finally:
        await admin.close()
    restricted = app_for(clerk, ("Tenant Admin",))

    hidden = await _post(restricted, _typed(line))
    linked = await _post(restricted, _typed(line, sales_order=order["id"]))
    missing = await _post(restricted, _typed(str(uuid4())))

    assert [response.status_code for response in (hidden, linked, missing)] == [400, 400, 400]
    assert hidden.json() == linked.json() == missing.json()
    # What the draft already bills is no reason to refuse other changes to it.
    row = {name: draft["lines"][0][name] for name in ("id", "item", "rate", "sales_order_line")}
    edited = await patch_doc(restricted, SALES_INVOICE, draft, {"lines": [{**row, "qty": "5"}]})
    assert edited.status_code == 200, edited.text


@pytest.fixture
async def without_sales(sales_tenant: dict[str, Any]) -> Callable[[], Awaitable[None]]:
    async def _disable() -> None:
        tenant_id = sales_tenant["tenant_id"]
        admin = await connect_admin()
        try:
            await admin.execute(
                "UPDATE meta.tenant_module SET state = 'disabled'"
                " WHERE tenant_id = $1 AND module = 'sales'",
                tenant_id,
            )
        finally:
            await admin.close()
        invalidate_feature_cache(str(tenant_id))
        clear_module_enabled_cache()

    return _disable


@pytest.mark.parametrize("level", ["order", "document"])
async def test_a_cleared_link_frees_what_it_billed(
    sales_tenant: dict[str, Any], level: str
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    note = await _delivery(app, masters, order)
    route, source, header, line = (
        ("sales-orders", order, "sales_order", "sales_order_line")
        if level == "order"
        else ("delivery-notes", note, "delivery_note", "delivery_note_line")
    )
    made = await _make(app, route, source["id"])
    path = f"/api/v1/resource/{SALES_INVOICE}/{made.json()['invoice']['id']}"
    draft = (await api_request(app, "GET", path)).json()
    row = {name: draft["lines"][0][name] for name in ("id", "item", "qty", "rate")}
    assert (await _make(app, route, source["id"])).status_code == 409

    cleared = await patch_doc(
        app,
        SALES_INVOICE,
        draft,
        {
            "sales_order": None,
            "delivery_note": None,
            "lines": [{**row, "sales_order_line": None, "delivery_note_line": None}],
        },
    )

    assert cleared.status_code == 200, cleared.text
    stored = (await api_request(app, "GET", path)).json()
    assert (stored[header], stored["lines"][0][line]) == (None, None)
    assert (await _make(app, route, source["id"])).status_code == 201
    submitted = await submit_doc(app, SALES_INVOICE, stored)
    assert submitted.status_code == 200, submitted.text


async def test_a_draft_outlives_the_module_of_its_order(
    sales_tenant: dict[str, Any], without_sales: Callable[[], Awaitable[None]]
) -> None:
    """Without Sales the links of a draft cannot be checked: clear them, then submit."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    draft = await create_doc(
        app, SALES_INVOICE, _typed(order["lines"][0]["id"], sales_order=order["id"])
    )
    await without_sales()
    refused = await submit_doc(app, SALES_INVOICE, draft)
    assert refused.status_code == 400, refused.text
    assert "clear the source links" in refused.text

    row = {name: draft["lines"][0][name] for name in ("id", "item", "qty", "rate")}
    change = {"sales_order": None, "lines": [{**row, "sales_order_line": None}]}
    cleared = await patch_doc(app, SALES_INVOICE, draft, change)
    assert cleared.status_code == 200, cleared.text
    submitted = await submit_doc(app, SALES_INVOICE, cleared.json())
    assert submitted.status_code == 200, submitted.text


async def test_lists_find_the_invoices_of_an_order(sales_tenant: dict[str, Any]) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    invoice = await create_doc(
        app, SALES_INVOICE, _typed(order["lines"][0]["id"], sales_order=order["id"].upper())
    )

    found = await api_request(
        app,
        "GET",
        f"/api/v1/resource/{SALES_INVOICE}",
        params={
            "filters": json.dumps({"field": "sales_order", "op": "=", "value": order["id"]}),
            "order_by": "-modified_at",
        },
    )

    assert found.status_code == 200, found.text
    assert [row["id"] for row in found.json()["items"]] == [invoice["id"]]
