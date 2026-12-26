"""A refusal says what takes up the quantity, to those who may know (issue #456)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    patch_doc,
    submit_doc,
)
from test_invoicing_overbilling import SALES_INVOICE, _delivery, _sales_masters, _sales_order

pytestmark = pytest.mark.db


async def _make(app: Any, order: dict[str, Any], qty: str | None = None, **headers: str) -> Any:
    lines = [{"line": order["lines"][0]["id"], "qty": qty}]
    return await api_request(
        app,
        "POST",
        f"/api/v1/invoicing/sales-orders/{order['id']}/make-invoice",
        json={"lines": lines} if qty is not None else {},
        headers=headers,
    )


async def _draft(app: Any, order: dict[str, Any], qty: str) -> dict[str, Any]:
    made = await _make(app, order, qty)
    assert made.status_code == 201, made.text
    invoice = await api_request(
        app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{made.json()['invoice']['id']}"
    )
    document: dict[str, Any] = invoice.json()
    return document


@asynccontextmanager
async def _only_with_remarks(role: str, remarks: str) -> AsyncIterator[None]:
    """``role`` sees the sales invoices with these remarks only."""
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.record_rule (entity_key, module, roles, apply_to, filter)"
            " VALUES ($1, 'taken-up-test', $2, '{read}', $3::jsonb)",
            SALES_INVOICE,
            [role],
            json.dumps({"field": "remarks", "op": "=", "value": remarks}),
        )
        invalidate_all_cached()
        yield
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 'taken-up-test'")
        invalidate_all_cached()
        await admin.close()


async def test_drafts_are_named_and_submitted_invoices_are_not(
    sales_tenant: dict[str, Any],
) -> None:
    """Somebody can submit or delete a draft; a submitted invoice is simply billed."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    billed, first, second = [await _draft(app, order, qty) for qty in ("4", "3", "3")]
    assert (await submit_doc(app, SALES_INVOICE, billed)).status_code == 200

    refused = await _make(app, order)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == (
        f"{order['name']} has nothing left to invoice."
        f" Taken up by drafts: {first['name']}, {second['name']}."
    )
    in_hungarian = await _make(app, order, **{"Accept-Language": "hu"})
    assert in_hungarian.json()["detail"] == (
        f"{order['name']}: nincs több számlázható mennyiség."
        f" Piszkozatok foglalják le: {first['name']}, {second['name']}."
    )

    for draft in (first, second):
        assert (await submit_doc(app, SALES_INVOICE, draft)).status_code == 200
    refused = await _make(app, order)
    assert refused.json()["detail"] == f"{order['name']} has nothing left to invoice."


async def test_a_long_list_of_drafts_is_cut_short(sales_tenant: dict[str, Any]) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="6")
    drafts = [await _draft(app, order, "1") for _ in range(6)]

    detail = (await _make(app, order)).json()["detail"]

    assert detail.endswith(f"{', '.join(draft['name'] for draft in drafts[:5])}, and others.")
    assert drafts[5]["name"] not in detail
    in_hungarian = await _make(app, order, **{"Accept-Language": "hu"})
    assert in_hungarian.json()["detail"].endswith(f"{drafts[4]['name']} és továbbiak.")


async def test_a_delivery_note_names_the_drafts_made_from_its_order(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order = await _sales_order(app, masters, qty="10")
    note = await _delivery(app, masters, order)
    draft = await _draft(app, order, "10")

    refused = await api_request(
        app, "POST", f"/api/v1/invoicing/delivery-notes/{note['id']}/make-invoice", json={}
    )

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"].endswith(f"Taken up by drafts: {draft['name']}.")


async def test_a_line_of_another_document_is_said_to_be_one(sales_tenant: dict[str, Any]) -> None:
    """Not "only 0 left", which sends people looking for a draft."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    masters = await _sales_masters(app)
    order, other = await _sales_order(app, masters), await _sales_order(app, masters)
    note = await _delivery(app, masters, order)

    for source, source_id, label in (
        ("sales-orders", order["id"], "sales order"),
        ("delivery-notes", note["id"], "delivery note"),
    ):
        refused = await api_request(
            app,
            "POST",
            f"/api/v1/invoicing/{source}/{source_id}/make-invoice",
            json={"lines": [{"line": other["lines"][0]["id"], "qty": "1"}]},
        )
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == f"Line 1 of the selection is not on this {label}."
        assert refused.json()["errors"][0]["field"] == "lines[0].line"


async def test_a_submit_that_no_longer_fits_names_the_drafts(
    sales_tenant: dict[str, Any],
) -> None:
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(app, await _sales_masters(app), qty="10")
    mine, other = await _draft(app, order, "1"), await _draft(app, order, "9")
    line = {"id": mine["lines"][0]["id"], "qty": "11"}
    mine = (await patch_doc(app, SALES_INVOICE, mine, {"lines": [line]})).json()

    refused = await submit_doc(app, SALES_INVOICE, mine)

    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == (
        "The quantity over-bills the sales order line: only 1 left to invoice."
        f" Taken up by drafts: {other['name']}."
    )
    assert refused.json()["errors"][0]["field"] == "lines[0].qty"

    # Never a negative rest: the other draft alone takes more than the order has.
    line = {"id": other["lines"][0]["id"], "qty": "15"}
    assert (await patch_doc(app, SALES_INVOICE, other, {"lines": [line]})).status_code == 200
    refused = await submit_doc(app, SALES_INVOICE, mine)
    assert "only 0 left to invoice" in refused.json()["detail"]


async def test_names_are_only_for_those_who_may_read_the_drafts(
    sales_tenant: dict[str, Any],
) -> None:
    """Hidden by a record rule, or no right to read invoices at all."""
    admin_app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    order = await _sales_order(admin_app, await _sales_masters(admin_app), qty="10")
    shown, hidden = await _draft(admin_app, order, "5"), await _draft(admin_app, order, "5")
    user, roles = sales_tenant["users"]["clerk"], ("Sales Manager", "Invoicing User")

    # Sales Manager alone: may invoice orders as far as Sales is concerned.
    refused = await _make(app_for(user, roles[:1]), order)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == (
        f"{order['name']} has nothing left to invoice. Taken up by other documents."
    )

    patched = await patch_doc(admin_app, SALES_INVOICE, shown, {"remarks": "for sales"})
    assert patched.status_code == 200, patched.text
    for remarks, wording in (
        ("nobody has this", "Taken up by other documents."),
        ("for sales", f"Taken up by drafts: {shown['name']}, and others."),
    ):
        async with _only_with_remarks("Invoicing User", remarks):
            refused = await _make(app_for(user, roles), order)
        assert refused.json()["detail"].endswith(f"to invoice. {wording}"), refused.text
        assert hidden["name"] not in refused.text
