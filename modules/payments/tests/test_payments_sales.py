"""Payment lifecycle, invoice outstanding amounts and ledger posting (issue #61).

End-to-end through the API: a submitted payment posts one balanced
voucher, moves the invoice through Partially Paid/Paid and restores it on
cancel. The acceptance criterion — outstanding amounts reconcile — is
asserted both on the invoice row and on the ledger legs.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_payment,
    fetch_gl,
    patch_doc,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
PAYMENT = "payments.PaymentEntry"
SETTINGS = "payments.PaymentSettings"


def _apps(tenants: dict[str, Any]) -> dict[str, Any]:
    users = tenants["users"]
    return {
        "admin": app_for(users["admin"], ("Tenant Admin",)),
        "clerk": app_for(users["clerk"], ("Payments User", "Accounts User", "Invoicing User")),
        "manager": app_for(
            users["manager"], ("Payments Manager", "Accounts Manager", "Invoicing Manager")
        ),
    }


async def _configure_advance(app: Any, account: Any) -> None:
    read = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    assert read.status_code == 200, read.text
    settings = read.json()
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": settings["version"], "advance_account": str(account)},
    )
    assert patched.status_code == 200, patched.text


async def test_partial_and_full_payment_move_invoice_status(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    apps = _apps(tenants)
    invoice = await submitted_invoice(apps["admin"], SALES, amount="100")
    assert invoice["outstanding_amount"] == "100.00"
    assert invoice["status"] == "Unpaid"

    payment = await create_payment(
        apps["clerk"],
        payment_account=accounts["6700"],
        amount="60",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="60")],
    )
    submitted = await submit_doc(apps["clerk"], PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    payment_doc = submitted.json()
    assert payment_doc["status"] == "Submitted"
    assert Decimal(payment_doc["unallocated_amount"]) == Decimal(0)

    reread = await api_request(apps["admin"], "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
    assert reread.status_code == 200, reread.text
    partial = reread.json()
    assert partial["outstanding_amount"] == "40.00"
    assert partial["status"] == "Partially Paid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, payment["id"])
        debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
        credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
        assert debit == credit == Decimal("60.00")
        by_account = {row["account"]: row for row in entries}
        assert Decimal(str(by_account[accounts["6700"]]["debit"])) == Decimal("60.00")
        assert Decimal(str(by_account[accounts["6000"]]["credit"])) == Decimal("60.00")
    finally:
        await admin.close()

    # Cancelling restores the outstanding amount and reverses the ledger.
    cancelled = await cancel_doc(apps["manager"], PAYMENT, payment_doc)
    assert cancelled.status_code == 200, cancelled.text
    reread = await api_request(apps["admin"], "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
    restored = reread.json()
    assert restored["outstanding_amount"] == "100.00"
    assert restored["status"] == "Unpaid"
    entries = await fetch_gl(await connect_admin(), tenants["tenant_id"], PAYMENT, payment["id"])
    total_debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
    total_credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
    assert total_debit == total_credit == 0

    # With the payment gone the invoice itself is cancellable again.
    invoice_doc = (
        await api_request(apps["admin"], "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
    ).json()
    invoice_cancelled = await cancel_doc(apps["admin"], SALES, invoice_doc)
    assert invoice_cancelled.status_code == 200, invoice_cancelled.text


async def test_full_payment_marks_invoice_paid(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _apps(tenants)["admin"]
    invoice = await submitted_invoice(app, SALES, amount="250")
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="250",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="250")],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
    assert reread["outstanding_amount"] == "0.00"
    assert reread["status"] == "Paid"

    # A paid invoice cannot be cancelled until its payment is cancelled.
    frozen = await cancel_doc(app, SALES, reread)
    assert frozen.status_code == 400, frozen.text
    assert "payment" in frozen.text.lower()


async def test_unallocated_remainder_posts_to_the_advance_account(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _apps(tenants)["admin"]
    invoice = await submitted_invoice(app, SALES, amount="100")
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="150",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="100")],
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert "advance" in refused.text.lower()

    await _configure_advance(app, accounts["6800"])
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    assert Decimal(submitted.json()["unallocated_amount"]) == Decimal("50.00")
    reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
    assert reread["outstanding_amount"] == "0.00"
    assert reread["status"] == "Paid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, payment["id"])
        by_account = {row["account"]: row for row in entries}
        assert Decimal(str(by_account[accounts["6700"]]["debit"])) == Decimal("150.00")
        assert Decimal(str(by_account[accounts["6000"]]["credit"])) == Decimal("100.00")
        assert Decimal(str(by_account[accounts["6800"]]["credit"])) == Decimal("50.00")
        debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
        credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
        assert debit == credit
    finally:
        await admin.close()


async def test_purchase_payment_credits_payable(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _apps(tenants)["admin"]
    invoice = await submitted_invoice(app, PURCHASE, amount="80")
    payment = await create_payment(
        app,
        payment_type="Pay",
        payment_account=accounts["6700"],
        amount="80",
        allocations=[allocation(invoice, invoice_type="Purchase Invoice", amount="80")],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{PURCHASE}/{invoice['id']}")).json()
    assert reread["outstanding_amount"] == "0.00"
    assert reread["status"] == "Paid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, payment["id"])
        by_account = {row["account"]: row for row in entries}
        assert Decimal(str(by_account[accounts["6300"]]["debit"])) == Decimal("80.00")
        assert Decimal(str(by_account[accounts["6700"]]["credit"])) == Decimal("80.00")
        debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
        credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
        assert debit == credit == Decimal("80.00")
    finally:
        await admin.close()


async def test_invoice_outstanding_is_not_client_editable(
    payments_tenants: dict[str, Any],
) -> None:
    app = _apps(payments_tenants)["admin"]
    invoice = await submitted_invoice(app, SALES, amount="100")
    patched = await patch_doc(app, SALES, invoice, {"outstanding_amount": "1.00"})
    assert patched.status_code == 400, patched.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
    assert reread["outstanding_amount"] == "100.00"


async def test_register_payment_route_creates_and_submits_for_the_invoice(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _apps(tenants)["admin"]
    invoice = await submitted_invoice(app, SALES, amount="100")
    response = await api_request(
        app,
        "POST",
        f"/api/v1/payments/invoices/{SALES}/{invoice['id']}/register-payment",
        json={
            "amount": "60",
            "posting_date": "2026-02-15",
            "payment_account": str(accounts["6700"]),
            "reference": "TRX-60",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["payment"]["status"] == "Submitted"
    assert Decimal(body["payment"]["unallocated_amount"]) == Decimal(0)
    assert Decimal(body["invoice"]["outstanding_amount"]) == Decimal(40)
    assert body["invoice"]["status"] == "Partially Paid"


async def test_hu_tax_invoice_payment_reconciles_the_vat_account(
    payments_tenants: dict[str, Any],
) -> None:
    from decimal import Decimal

    from erp_tax_hu import module as tax_hu_module

    tenants = payments_tenants
    accounts = tenants["accounts"]
    apps = _apps(tenants)
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
            tenants["tenant_id"],
        )
        await tax_hu_module.on_install(
            type("Ctx", (), {"tenant_id": tenants["tenant_id"], "connection": admin})()  # type: ignore[arg-type]
        )
        await admin.execute(
            "INSERT INTO core.tax_settings (tenant_id, name, provider)"
            " VALUES ($1, 'TAXSET-PAY', 'hu')"
            " ON CONFLICT (tenant_id) DO UPDATE SET provider = 'hu'",
            tenants["tenant_id"],
        )
        invoice = await submitted_invoice(apps["admin"], SALES, amount="100")
        assert invoice["tax_total"] == "27.00"
        assert invoice["grand_total"] == "127.00"
        assert invoice["outstanding_amount"] == "127.00"
        tax_rows = await admin.fetch(
            "SELECT tax_amount FROM invoicing.sales_invoice_tax"
            " WHERE tenant_id = $1 AND parent_id = $2",
            tenants["tenant_id"],
            invoice["id"],
        )
        assert sum((Decimal(str(row["tax_amount"])) for row in tax_rows), Decimal(0)) == Decimal(
            "27.00"
        )

        payment = await create_payment(
            apps["clerk"],
            payment_account=accounts["6700"],
            amount="127",
            allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="127")],
        )
        submitted = await submit_doc(apps["clerk"], PAYMENT, payment)
        assert submitted.status_code == 200, submitted.text
        paid = (
            await api_request(apps["admin"], "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
        ).json()
        assert paid["outstanding_amount"] == "0.00"
        assert paid["status"] == "Paid"

        vat_credit = await admin.fetchval(
            "SELECT coalesce(sum(credit), 0) FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_entity = $2 AND source_id = $3"
            " AND account = $4 AND is_reversal = false",
            tenants["tenant_id"],
            SALES,
            invoice["id"],
            accounts["6200"],
        )
        assert Decimal(str(vat_credit)) == Decimal("27.00")
    finally:
        try:
            for table in ("tax_rate", "tax_category", "tax_settings"):
                await admin.execute(
                    f"DELETE FROM tax_hu.{table} WHERE tenant_id = $1",
                    tenants["tenant_id"],
                )
            await admin.execute(
                "DELETE FROM core.tax_settings WHERE tenant_id = $1", tenants["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'tax_hu'",
                tenants["tenant_id"],
            )
        finally:
            await admin.close()


async def test_a_registered_payment_waits_for_its_approval_workflow(
    payments_tenants: dict[str, Any],
) -> None:
    """A person asks for this payment, so its workflow submits it (#410, #424)."""
    tenants = payments_tenants
    tenant_id = tenants["tenant_id"]
    app = _apps(tenants)["admin"]
    invoice = await submitted_invoice(app, SALES, amount="100")
    workflow = {
        "workflow": "Payment approval",
        "states": [
            {"name": "New", "docstatus": 0},
            {"name": "Posted", "docstatus": 1},
            {"name": "Reversed", "docstatus": 2},
        ],
        "transitions": [
            {"name": "Post", "from": "New", "to": "Posted", "roles": ["Tenant Admin"]},
            {"name": "Reverse", "from": "Posted", "to": "Reversed", "roles": ["Tenant Admin"]},
        ],
    }
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'workflow', $3::jsonb)",
            tenant_id,
            PAYMENT,
            json.dumps(workflow),
        )
        response = await api_request(
            app,
            "POST",
            f"/api/v1/payments/invoices/{SALES}/{invoice['id']}/register-payment",
            json={
                "amount": "60",
                "posting_date": "2026-02-15",
                "payment_account": str(tenants["accounts"]["6700"]),
            },
        )
        assert response.status_code == 200, response.text
        payment = response.json()["payment"]
        assert (payment["docstatus"], payment["workflow_state"]) == (0, "New")
        assert payment["allocations"][0]["allocated_amount"] == "60"
        # Nothing is paid or posted before the approval.
        assert Decimal(response.json()["invoice"]["outstanding_amount"]) == 100
        posted = "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2"
        assert await admin.fetchval(posted, tenant_id, UUID(payment["id"])) == 0
        path = f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions"
        plain = await api_request(app, "POST", f"{path}/submit", json={"version": 1})
        assert plain.status_code == 400, plain.text
        approved = await api_request(
            app, "POST", f"{path}/Post", json={"version": payment["version"]}
        )
        assert approved.status_code == 200, approved.text
        paid = await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
        assert Decimal(paid.json()["outstanding_amount"]) == 40
        assert await admin.fetchval(posted, tenant_id, UUID(payment["id"])) > 0
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await admin.close()
