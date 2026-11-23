"""Invoice payment tracking and the 0002 backfill (issue #61)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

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
REPO_ROOT = Path(__file__).resolve().parents[3]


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


async def test_0002_backfill_updates_existing_submitted_invoices(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    tenant_id = tenants["tenant_id"]
    owner = tenants["users"]["admin"]["user_id"]
    admin = await connect_admin()
    try:
        sales_id = uuid4()
        purchase_id = uuid4()
        await admin.execute(
            "INSERT INTO invoicing.sales_invoice"
            " (id, tenant_id, name, customer, posting_date, docstatus, status,"
            "  grand_total, outstanding_amount, owner_id, created_by, modified_by)"
            " VALUES ($1, $2, 'SINV-BACKFILL', 'ACME', '2026-02-10', 1, 'Unpaid',"
            "  120, 0, $3, $3, $3)",
            sales_id,
            tenant_id,
            owner,
        )
        await admin.execute(
            "INSERT INTO invoicing.purchase_invoice"
            " (id, tenant_id, name, supplier, posting_date, docstatus, status,"
            "  grand_total, outstanding_amount, owner_id, created_by, modified_by)"
            " VALUES ($1, $2, 'PINV-BACKFILL', 'ACME', '2026-02-10', 1, 'Unpaid',"
            "  80, 0, $3, $3, $3)",
            purchase_id,
            tenant_id,
            owner,
        )
        migration = (
            REPO_ROOT / "modules" / "invoicing" / "migrations" / "0002_payment_tracking.sql"
        ).read_text()
        statements = re.findall(
            r"update invoicing\.(?:sales|purchase)_invoice.*?;", migration, re.S
        )
        assert len(statements) == 2
        for statement in statements:
            await admin.execute(statement)
        sales = await admin.fetchrow(
            "SELECT outstanding_amount, status FROM invoicing.sales_invoice WHERE id = $1",
            sales_id,
        )
        purchase = await admin.fetchrow(
            "SELECT outstanding_amount, status FROM invoicing.purchase_invoice WHERE id = $1",
            purchase_id,
        )
        assert float(sales["outstanding_amount"]) == 120
        assert float(purchase["outstanding_amount"]) == 80
        assert sales["status"] == "Unpaid"
        assert purchase["status"] == "Unpaid"

        # The status CHECK was recreated with Partially Paid on existing rows.
        await admin.execute(
            "UPDATE invoicing.sales_invoice SET status = 'Partially Paid' WHERE id = $1",
            UUID(str(sales_id)),
        )
    finally:
        await admin.close()
