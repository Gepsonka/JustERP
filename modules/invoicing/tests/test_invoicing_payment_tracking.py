"""Invoice payment tracking (issue #61)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"


async def test_cancelled_invoice_clears_outstanding_and_amend_restores_it(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(app, SALES, lines=[{"item": "A", "qty": "1", "rate": "100"}])
    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["outstanding_amount"] == "100.00"
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}/{invoice['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["outstanding_amount"] == "0"
    amended = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}/{invoice['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code == 200, amended.text
    assert amended.json()["outstanding_amount"] == "0"
    resubmitted = await submit_doc(app, SALES, amended.json())
    assert resubmitted.status_code == 200, resubmitted.text
    assert resubmitted.json()["outstanding_amount"] == "100.00"


async def test_invoicing_service_guards_each_layer(invoicing_tenants: dict[str, Any]) -> None:
    from decimal import Decimal

    from erp_core import errors
    from erp_invoicing.service import PARTIALLY_PAID, InvoiceService, invoice_status

    tenants = invoicing_tenants
    admin = await connect_admin()
    service = InvoiceService()
    tenant_id = tenants["tenant_id"]
    owner = tenants["users"]["admin"]["user_id"]
    try:
        rows: dict[str, UUID] = {}
        for name, docstatus, outstanding in (
            ("SINV-SVC-OPEN", 1, 50),
            ("SINV-SVC-RESTORE", 1, 10),
            ("SINV-SVC-DRAFT", 0, 0),
        ):
            rows[name] = await admin.fetchval(
                "INSERT INTO invoicing.sales_invoice"
                " (tenant_id, name, customer, posting_date, docstatus, status,"
                "  grand_total, outstanding_amount, owner_id, created_by, modified_by)"
                " VALUES ($1, $2, 'ACME', '2026-02-10', $3, 'Unpaid', 100, $4, $5, $5, $5)"
                " RETURNING id",
                tenant_id,
                name,
                docstatus,
                outstanding,
                owner,
            )
        with pytest.raises(errors.ValidationError, match="only 50"):
            await service.apply_allocations(
                admin,
                tenant_id=tenant_id,
                allocations=[
                    {
                        "invoice_entity": SALES,
                        "invoice": rows["SINV-SVC-OPEN"],
                        "amount": Decimal(51),
                    }
                ],
            )
        with pytest.raises(errors.ValidationError, match="over-restore"):
            await service.apply_allocations(
                admin,
                tenant_id=tenant_id,
                allocations=[
                    {
                        "invoice_entity": SALES,
                        "invoice": rows["SINV-SVC-RESTORE"],
                        "amount": Decimal(95),
                    }
                ],
                reverse=True,
            )
        with pytest.raises(errors.ValidationError, match="not a submitted"):
            await service.apply_allocations(
                admin,
                tenant_id=tenant_id,
                allocations=[
                    {
                        "invoice_entity": SALES,
                        "invoice": rows["SINV-SVC-DRAFT"],
                        "amount": Decimal(1),
                    }
                ],
            )
        assert invoice_status(Decimal(100), Decimal("0.5")) == PARTIALLY_PAID
        assert invoice_status(Decimal(100), Decimal(0)) == "Paid"
    finally:
        await admin.close()
