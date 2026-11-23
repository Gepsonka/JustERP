"""Purchase invoice posting (issue #60, ARCHITECTURE.md §20).

A purchase invoice debits the expense account (or a line's own expense
account) and tax receivable, and credits payable. Submitting posts one
balanced voucher; cancelling appends the reversals, so the accounts net
to zero.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    fetch_gl,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.PurchaseInvoice"


async def test_purchase_invoice_posts_expense_tax_and_payable(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        INVOICE,
        lines=[
            {"item": "Paper", "qty": "2", "rate": "100"},
            {"item": "Coffee", "qty": "1", "rate": "50", "tax_rate": "10"},
        ],
    )
    assert invoice["subtotal"] == "250.00"
    # Tax is per line: 2 x 100 at 0% plus 1 x 50 at 10%.
    assert invoice["tax_total"] == "5.00"
    assert invoice["grand_total"] == "255.00"

    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "Unpaid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        assert len(entries) == 3
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("255.00")
        by_account = {entry["account"]: entry for entry in entries}
        assert Decimal(str(by_account[accounts["6400"]]["debit"])) == Decimal("250.00")
        assert Decimal(str(by_account[accounts["6500"]]["debit"])) == Decimal("5.00")
        assert Decimal(str(by_account[accounts["6300"]]["credit"])) == Decimal("255.00")
        assert by_account[accounts["6300"]]["party_type"] == "Supplier"
        assert by_account[accounts["6300"]]["party"] == "ACME"

        cancelled = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{INVOICE}/{invoice['id']}/actions/cancel",
            json={"version": submitted.json()["version"]},
        )
        assert cancelled.status_code == 200, cancelled.text
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        assert len(entries) == 6
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal(0)
    finally:
        await admin.close()


async def test_line_expense_account_overrides_the_settings_default(
    invoicing_tenants: dict[str, Any],
) -> None:
    """A line's expense_account posts that group instead of the default."""
    tenants = invoicing_tenants
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        INVOICE,
        lines=[
            {"item": "Paper", "qty": "1", "rate": "10"},
            {
                "item": "Coffee",
                "qty": "1",
                "rate": "90",
                "expense_account": str(accounts["6100"]),
            },
        ],
    )
    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        by_account = {entry["account"]: entry for entry in entries}
        assert Decimal(str(by_account[accounts["6400"]]["debit"])) == Decimal("10.00")
        assert Decimal(str(by_account[accounts["6100"]]["debit"])) == Decimal("90.00")
        assert Decimal(str(by_account[accounts["6300"]]["credit"])) == Decimal("100.00")
    finally:
        await admin.close()
