"""Invoicing tenant isolation (issue #60, ARCHITECTURE.md §5).

Every statement is scoped to the request tenant by the engine, and every
generic path must also read a foreign document as 404 and refuse a link to
a foreign row, so ids from another tenant never leak existence. The
second tenant's real ids are used.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES_INVOICE = "invoicing.SalesInvoice"
PURCHASE_INVOICE = "invoicing.PurchaseInvoice"
INVOICES = (SALES_INVOICE, PURCHASE_INVOICE)


def _apps(tenants: dict[str, Any]) -> tuple[Any, Any]:
    return (
        app_for(tenants["users"]["admin"], ("Tenant Admin",)),
        app_for(tenants["other"], ("Tenant Admin",)),
    )


@pytest.mark.parametrize("invoice", INVOICES)
async def test_foreign_invoice_reads_patch_and_cancel_as_404(
    invoicing_tenants: dict[str, Any], invoice: str
) -> None:
    ours, theirs = _apps(invoicing_tenants)
    foreign = await seed_invoice(
        theirs, invoice, lines=[{"item": "Theirs", "qty": "1", "rate": "10"}]
    )
    read = await api_request(ours, "GET", f"/api/v1/resource/{invoice}/{foreign['id']}")
    assert read.status_code == 404, read.text
    patched = await patch_doc(ours, invoice, foreign, {"remarks": "hijack"})
    assert patched.status_code == 404, patched.text
    submitted = await submit_doc(theirs, invoice, foreign)
    assert submitted.status_code == 200, submitted.text
    cancelled = await cancel_doc(ours, invoice, submitted.json())
    assert cancelled.status_code == 404, cancelled.text

    # Our list never contains the other tenant's document either.
    listed = await api_request(ours, "GET", f"/api/v1/resource/{invoice}?limit=100")
    assert listed.status_code == 200, listed.text
    assert foreign["id"] not in {item["id"] for item in listed.json()["items"]}


@pytest.mark.parametrize("invoice", INVOICES)
async def test_foreign_account_links_are_refused(
    invoicing_tenants: dict[str, Any], invoice: str
) -> None:
    ours, _ = _apps(invoicing_tenants)
    other_account = str(invoicing_tenants["other_accounts"]["6100"])
    line_field = "income_account" if invoice == SALES_INVOICE else "expense_account"
    party = {"customer": "ACME"} if invoice == SALES_INVOICE else {"supplier": "ACME"}
    response = await api_request(
        ours,
        "POST",
        f"/api/v1/resource/{invoice}",
        json={
            **party,
            "posting_date": "2026-02-10",
            "lines": [{"item": "A", "qty": "1", "rate": "10", line_field: other_account}],
        },
    )
    assert response.status_code == 400, response.text
    assert line_field in response.text


async def test_a_foreign_source_document_is_refused(sales_tenant: dict[str, Any]) -> None:
    """Its line and the document itself, both when the invoice is saved."""
    tenants = sales_tenant
    ours, theirs = _apps(tenants)
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " SELECT $1, module, 'enabled' FROM meta.tenant_module"
            " WHERE tenant_id = $2 AND module IN ('crm', 'inventory', 'sales')"
            " ON CONFLICT DO NOTHING",
            tenants["other"]["tenant_id"],
            tenants["tenant_id"],
        )
    finally:
        await admin.close()
    # The other tenant can create an order once Sales is enabled for it.
    customer = await create_doc(theirs, "crm.Customer", {"customer_name": "Other Co"})
    item = await create_doc(theirs, "inventory.Item", {"item_code": "O-W", "item_name": "O widget"})
    foreign_order = await create_doc(
        theirs,
        "sales.SalesOrder",
        {
            "customer": customer["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": "1", "rate": "10"}],
        },
    )
    submitted = await submit_doc(theirs, "sales.SalesOrder", foreign_order)
    assert submitted.status_code == 200, submitted.text

    line = {"item": "Widget", "qty": "1", "rate": "10"}
    values = {
        "customer": "ACME",
        "posting_date": "2026-02-10",
        "sales_order": foreign_order["id"],
        "lines": [{**line, "sales_order_line": foreign_order["lines"][0]["id"]}],
    }
    unsaved = await api_request(ours, "POST", f"/api/v1/resource/{SALES_INVOICE}", json=values)
    assert unsaved.status_code == 400, unsaved.text
    assert unsaved.json()["errors"][0]["code"] == "not_a_linked_line"

    without_line = await api_request(
        ours, "POST", f"/api/v1/resource/{SALES_INVOICE}", json={**values, "lines": [line]}
    )
    assert without_line.status_code == 400, without_line.text
    [error] = without_line.json()["errors"]
    assert (error["field"], error["code"]) == ("sales_order", "invoicing.error.source_not_found")


async def test_ledger_rows_stay_tenant_scoped(invoicing_tenants: dict[str, Any]) -> None:
    tenants = invoicing_tenants
    ours, _theirs = _apps(tenants)
    invoice = await seed_invoice(
        ours, SALES_INVOICE, lines=[{"item": "A", "qty": "1", "rate": "10"}]
    )
    submitted = await submit_doc(ours, SALES_INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        ours_count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1",
            tenants["tenant_id"],
        )
        theirs_count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1",
            tenants["other"]["tenant_id"],
        )
        assert ours_count > 0
        assert theirs_count == 0
    finally:
        await admin.close()
