"""Billing a delivery or receipt without the right to read its order (issue #501).

The invoice then names no order: neither the document nor its lines give an id
away. What it bills counts against the order all the same.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.permissions import RIGHTS
from erp_invoicing import source_access
from erp_invoicing.sources import document_source
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    patch_doc,
    submit_doc,
)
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


async def _sources(
    app: Any, area: str, masters: dict[str, Any], order: dict[str, Any]
) -> dict[str, str]:
    """A submitted order and delivery (or receipt) and a draft of each, by what they are."""
    sales = area == "sales"
    made = await api_request(
        app,
        "POST",
        f"/api/v1/{area}/orders/{order['id']}/{'make-delivery' if sales else 'make-receipt'}",
        json={"warehouse": masters["warehouse"]["id"]},
    )
    assert made.status_code == 201, made.text
    party = "customer" if sales else "supplier"
    line = {"item": masters["item"]["id"], "qty": "1", "rate": "50"}
    draft = await create_doc(
        app,
        SALES_ORDER if sales else PURCHASE_ORDER,
        {party: masters[party]["id"], "order_date": "2026-02-01", "lines": [line]},
    )
    return {
        "order": order["id"],
        "draft order": draft["id"],
        "draft document": made.json()["id"] if sales else made.json()["receipt"]["id"],
    }


def _named(entity: str, **header: Any) -> dict[str, Any]:
    party = "customer" if entity == SALES_INVOICE else "supplier"
    line = {"item": "Work", "qty": "1", "rate": "50"}
    return {party: "ACME", "posting_date": "2026-02-10", "lines": [line], **header}


async def _refused_alike(biller: Any, entity: str, header: str, sources: list[str]) -> None:
    """Saving, on create and update, answers the same for each source and for no document."""
    draft = await create_doc(biller, entity, _named(entity))
    path = f"/api/v1/resource/{entity}"
    answers = []
    for source in (*sources, str(uuid4())):
        for refused in (
            await api_request(biller, "POST", path, json=_named(entity, **{header: source})),
            await patch_doc(biller, entity, draft, {header: source}),
        ):
            assert source not in refused.text
            answers.append(
                (refused.status_code, refused.json()["detail"], refused.json()["errors"])
            )
    assert [answer for answer in answers if answer != answers[0]] == []
    assert answers[0][0] == 400
    [error] = answers[0][2]
    assert (error["field"], error["code"]) == (header, "invoicing.error.source_not_found")
    stored = await api_request(biller, "GET", f"{path}/{draft['id']}")
    assert (stored.json()[header], stored.json()["version"]) == (None, draft["version"])


async def _submit_refused_alike(
    biller: Any, entity: str, table: str, header: str, sources: list[str]
) -> None:
    """The same for a link that got into the draft some other way."""
    admin = await connect_admin()
    answers = []
    try:
        for source in (*sources, str(uuid4())):
            draft = await create_doc(biller, entity, _named(entity))
            await admin.execute(
                f"UPDATE {table} SET {header} = $2 WHERE id = $1",  # noqa: S608 names from this file
                UUID(draft["id"]),
                UUID(source),
            )
            refused = await submit_doc(biller, entity, draft)
            answers.append(
                (refused.status_code, refused.json()["detail"], refused.json()["errors"])
            )
    finally:
        await admin.close()
    assert [answer for answer in answers if answer != answers[0]] == []
    assert answers[0][0] == 400
    assert "unknown or not submitted" in answers[0][1]


async def _foreign_order(tenants: dict[str, Any], area: str) -> str:
    """An order of another tenant."""
    admin = await connect_admin()
    try:
        for module in ("crm", "inventory", area):
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
                tenants["other"]["tenant_id"],
                module,
            )
    finally:
        await admin.close()
    if area == "sales":
        app = app_for(tenants["other"], ("Tenant Admin",))
        return str((await _sales_order(app, await _sales_masters(app)))["id"])
    app = app_for(tenants["other"], PURCHASE_ROLES)
    return str((await _purchase_order(app, await _purchase_masters(app)))["id"])


async def test_a_sales_invoice_does_not_tell_which_sources_exist(
    sales_tenant: dict[str, Any], hide: Hide
) -> None:
    owner = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(owner)
    order = await _sales_order(owner, masters)
    delivered = await _delivery(owner, masters, order)
    sources = await _sources(owner, "sales", masters, await _sales_order(owner, masters))
    foreign = await _foreign_order(sales_tenant, "sales")
    biller = app_for(sales_tenant["users"]["manager"], ("Invoicing Manager", BILLER["sales"]))

    await hide(BILLER["sales"], "sales.SalesOrder", "sales.DeliveryNote", own=True)
    for _ in range(2):  # hidden record by record, then the whole entity
        await _refused_alike(
            biller,
            SALES_INVOICE,
            "sales_order",
            [sources["order"], sources["draft order"], foreign, delivered["id"]],
        )
        await _refused_alike(
            biller,
            SALES_INVOICE,
            "delivery_note",
            [delivered["id"], sources["draft document"], order["id"]],
        )
        await hide(BILLER["sales"], "sales.SalesOrder", "sales.DeliveryNote")
    table = "invoicing.sales_invoice"
    await _submit_refused_alike(
        biller, SALES_INVOICE, table, "sales_order", [sources["draft order"], foreign]
    )
    await _submit_refused_alike(
        biller, SALES_INVOICE, table, "delivery_note", [sources["draft document"]]
    )


async def test_a_purchase_invoice_does_not_tell_which_sources_exist(
    purchasing_tenant: dict[str, Any], hide: Hide
) -> None:
    owner = app_for(purchasing_tenant["users"]["admin"], PURCHASE_ROLES)
    masters = await _purchase_masters(owner)
    order = await _purchase_order(owner, masters)
    received = await _receipt(owner, masters, order)
    sources = await _sources(owner, "purchasing", masters, await _purchase_order(owner, masters))
    foreign = await _foreign_order(purchasing_tenant, "purchasing")
    biller = app_for(
        purchasing_tenant["users"]["manager"], ("Invoicing Manager", BILLER["purchasing"])
    )

    hidden = ("purchasing.PurchaseOrder", "purchasing.PurchaseReceipt")
    await hide(BILLER["purchasing"], *hidden, own=True)
    for _ in range(2):  # hidden record by record, then the whole entity
        await _refused_alike(
            biller,
            PURCHASE_INVOICE,
            "purchase_order",
            [sources["order"], sources["draft order"], foreign, received["id"]],
        )
        await _refused_alike(
            biller,
            PURCHASE_INVOICE,
            "purchase_receipt",
            [received["id"], sources["draft document"], order["id"]],
        )
        await hide(BILLER["purchasing"], *hidden)
    table = "invoicing.purchase_invoice"
    await _submit_refused_alike(
        biller, PURCHASE_INVOICE, table, "purchase_order", [sources["draft order"], foreign]
    )
    await _submit_refused_alike(
        biller, PURCHASE_INVOICE, table, "purchase_receipt", [sources["draft document"]]
    )


async def test_both_links_are_named_when_both_are_refused(sales_tenant: dict[str, Any]) -> None:
    owner = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    header = {"sales_order": str(uuid4()), "delivery_note": str(uuid4())}
    refused = await api_request(
        owner, "POST", f"/api/v1/resource/{SALES_INVOICE}", json=_named(SALES_INVOICE, **header)
    )
    assert refused.status_code == 400, refused.text
    assert [error["field"] for error in refused.json()["errors"]] == list(header)


@pytest.mark.parametrize(
    ("user", "role"), [("manager", "Invoicing Manager"), ("admin", "Tenant Admin")]
)
async def test_without_sales_the_answer_is_the_same(
    invoicing_tenants: dict[str, Any], user: str, role: str
) -> None:
    """Also for an administrator, who has a right to the orders once Sales is switched on."""
    biller = app_for(invoicing_tenants["users"][user], (role,))
    for entity, header in (
        (SALES_INVOICE, "sales_order"),
        (SALES_INVOICE, "delivery_note"),
        (PURCHASE_INVOICE, "purchase_order"),
        (PURCHASE_INVOICE, "purchase_receipt"),
    ):
        await _refused_alike(biller, entity, header, [str(uuid4())])


async def test_the_answer_is_the_same_where_sales_is_not_installed(
    invoicing_tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server without the module does not even know the entity."""
    monkeypatch.setattr(
        source_access,
        "document_source",
        lambda kind: replace(document_source(kind), order_key="sales.NotInstalled"),
    )
    biller = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    await _refused_alike(biller, SALES_INVOICE, "sales_order", [])


async def test_a_stored_link_stays_for_somebody_who_may_not_read_the_order(
    sales_tenant: dict[str, Any], hide: Hide
) -> None:
    owner = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(owner)
    order = await _sales_order(owner, masters, qty="10")
    draft = await _invoice(owner, SALES_INVOICE, await _make(owner, "sales-orders", order["id"]))
    await hide(BILLER["sales"], "sales.SalesOrder", "sales.SalesOrderLine")
    biller = app_for(sales_tenant["users"]["manager"], ("Invoicing Manager", BILLER["sales"]))

    # A form sends the fields it does not change as well, in any spelling.
    link = order["id"].upper()
    changed = await patch_doc(
        biller, SALES_INVOICE, draft, {"sales_order": link, "due_date": "2027-01-01"}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["sales_order"] == order["id"]
    submitted = await submit_doc(biller, SALES_INVOICE, changed.json())
    assert submitted.status_code == 200, submitted.text
    cancelled = await cancel_doc(biller, SALES_INVOICE, submitted.json())
    assert cancelled.status_code == 200, cancelled.text
    amended = await api_request(
        biller,
        "POST",
        f"/api/v1/resource/{SALES_INVOICE}/{draft['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code in (200, 201), amended.text
    assert amended.json()["sales_order"] == order["id"]

    # Emptied is emptied: then the link is a new one again.
    bare = await _invoice(
        owner,
        SALES_INVOICE,
        await _make(owner, "sales-orders", (await _sales_order(owner, masters))["id"]),
    )
    linked, line = bare["sales_order"], {"item": "Work", "qty": "1", "rate": "50"}
    emptied = await patch_doc(biller, SALES_INVOICE, bare, {"sales_order": None, "lines": [line]})
    assert emptied.status_code == 200, emptied.text
    refused = await patch_doc(biller, SALES_INVOICE, emptied.json(), {"sales_order": linked})
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "invoicing.error.source_not_found"
