"""Submitted-invoice write guards (issue #60, ARCHITECTURE.md §11).

Submitting freezes the document: header fields (``remarks``, links,
amounts) and child rows reject a PATCH with a clear error, and the
server-managed status cannot be written even though it is
``allow_on_submit``. Cancelling with a stale version is a 409. Both
invoice entities share the same lifecycle guard, so the matrix runs on
both.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES_INVOICE = "invoicing.SalesInvoice"
PURCHASE_INVOICE = "invoicing.PurchaseInvoice"
INVOICES = (SALES_INVOICE, PURCHASE_INVOICE)


@pytest.mark.parametrize("invoice", INVOICES)
async def test_submitted_invoice_rejects_header_and_line_patches(
    invoicing_tenants: dict[str, Any], invoice: str
) -> None:
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    created = await seed_invoice(app, invoice, lines=[{"item": "Widget", "qty": "2", "rate": "10"}])
    submitted = await submit_doc(app, invoice, created)
    assert submitted.status_code == 200, submitted.text
    document = submitted.json()

    frozen = await patch_doc(app, invoice, document, {"remarks": "late edit"})
    assert frozen.status_code == 400, frozen.text
    status = await patch_doc(app, invoice, document, {"status": "Paid"})
    assert status.status_code == 400, status.text

    lines = await patch_doc(
        app,
        invoice,
        document,
        {"lines": [{"item": "Other", "qty": "1", "rate": "99"}]},
    )
    assert lines.status_code == 400, lines.text

    reread = await api_request(app, "GET", f"/api/v1/resource/{invoice}/{document['id']}")
    assert reread.status_code == 200, reread.text
    current = reread.json()
    assert current["remarks"] is None
    assert current["status"] == "Unpaid"
    assert current["lines"][0]["qty"] == "2"

    admin = await connect_admin()
    try:
        count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_id = $2 AND is_reversal = false",
            tenants["tenant_id"],
            document["id"],
        )
        # Party leg plus one income/expense leg (no tax on this invoice).
        assert count == 2
    finally:
        await admin.close()

    stale = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{invoice}/{document['id']}/actions/cancel",
        json={"version": document["version"] - 1},
    )
    assert stale.status_code == 409, stale.text


async def test_status_is_server_managed_on_a_draft(
    invoicing_tenants: dict[str, Any],
) -> None:
    """A draft cannot be pushed to Paid or Unpaid through the API."""
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app, SALES_INVOICE, lines=[{"item": "Widget", "qty": "1", "rate": "10"}]
    )
    for status in ("Paid", "Unpaid", "Bogus"):
        response = await patch_doc(app, SALES_INVOICE, invoice, {"status": status})
        assert response.status_code == 400, response.text
        assert any(error["field"] == "status" for error in response.json()["errors"])
    reread = await api_request(app, "GET", f"/api/v1/resource/{SALES_INVOICE}/{invoice['id']}")
    assert reread.json()["status"] == "Draft"
