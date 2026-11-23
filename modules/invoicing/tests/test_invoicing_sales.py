"""Sales invoice lifecycle and ledger posting (issue #60, ARCHITECTURE.md §20).

End-to-end through the API: totals are computed server-side, submitting
posts one balanced voucher (debit receivable, credit income and tax
payable) and marks the invoice Unpaid, cancelling appends reversals and
marks it Cancelled, and an amended invoice posts a fresh voucher. The
acceptance criterion — submit and cancel keep the GL balanced — is
asserted on the ledger rows themselves.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    create_account,
    fetch_gl,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
LEDGER = "accounting.gl_entry"


def _balanced(rows: list[dict[str, Any]]) -> bool:
    debit = sum((Decimal(str(row["debit"])) for row in rows), Decimal(0))
    credit = sum((Decimal(str(row["credit"])) for row in rows), Decimal(0))
    return debit == credit == Decimal("220.00")


async def test_submit_posts_balanced_voucher_and_cancel_reverses(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        INVOICE,
        lines=[{"item": "Widget", "qty": "2", "rate": "100"}],
        tax_rate="10",
    )
    assert invoice["subtotal"] == "200.00"
    assert invoice["tax_total"] == "20.00"
    assert invoice["grand_total"] == "220.00"
    assert invoice["status"] == "Draft"
    assert invoice["base_currency"] == "USD"
    assert invoice["exchange_rate"] == "1"

    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    submitted_doc = submitted.json()
    assert submitted_doc["docstatus"] == 1
    assert submitted_doc["status"] == "Unpaid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        assert len(entries) == 3
        assert _balanced(entries)
        by_account = {entry["account"]: entry for entry in entries}
        assert Decimal(str(by_account[accounts["6000"]]["debit"])) == Decimal("220.00")
        assert Decimal(str(by_account[accounts["6100"]]["credit"])) == Decimal("200.00")
        assert Decimal(str(by_account[accounts["6200"]]["credit"])) == Decimal("20.00")
        assert by_account[accounts["6000"]]["party_type"] == "Customer"
        assert by_account[accounts["6000"]]["party"] == "ACME"
        assert by_account[accounts["6000"]]["transaction_currency"] is None

        # Cancelling appends one reversal per original and keeps the sums flat.
        cancelled = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{INVOICE}/{invoice['id']}/actions/cancel",
            json={"version": submitted_doc["version"]},
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "Cancelled"
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        assert len(entries) == 6
        assert sum(1 for entry in entries if entry["is_reversal"]) == 3
        total_debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        total_credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert total_debit == total_credit == Decimal(0)
    finally:
        await admin.close()

    # A cancelled document cannot be cancelled twice.
    again = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{INVOICE}/{invoice['id']}/actions/cancel",
        json={"version": cancelled.json()["version"]},
    )
    assert again.status_code == 400, again.text


async def test_amend_posts_a_fresh_voucher(invoicing_tenants: dict[str, Any]) -> None:
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(app, INVOICE, lines=[{"item": "Widget", "qty": "1", "rate": "50"}])
    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{INVOICE}/{invoice['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text

    amended = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{INVOICE}/{invoice['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code == 200, amended.text
    copy = amended.json()
    assert copy["id"] != invoice["id"]
    assert copy["docstatus"] == 0
    assert copy["status"] == "Draft"
    assert copy["grand_total"] == "50.00"
    assert copy["lines"][0]["amount"] == "50.00"

    resubmitted = await submit_doc(app, INVOICE, copy)
    assert resubmitted.status_code == 200, resubmitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], INVOICE, copy["id"])
        assert len(entries) == 2
        debit = sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))
        credit = sum((Decimal(str(entry["credit"])) for entry in entries), Decimal(0))
        assert debit == credit == Decimal("50.00")
    finally:
        await admin.close()


async def test_submit_refuses_without_a_receivable_account(
    invoicing_tenants: dict[str, Any],
) -> None:
    """A tenant with no receivable account is refused with a clear error."""
    tenants = invoicing_tenants
    admin = await connect_admin()
    try:
        await admin.execute(
            "DELETE FROM accounting.account WHERE tenant_id = $1 AND account_type = 'receivable'",
            tenants["tenant_id"],
        )
    finally:
        await admin.close()
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app, INVOICE, lines=[{"item": "Service", "qty": "1", "rate": "10"}]
    )
    response = await submit_doc(app, INVOICE, invoice)
    assert response.status_code == 400, response.text
    assert "receivable" in response.text.lower()
    # Nothing posted and the document stays a draft.
    admin = await connect_admin()
    try:
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
                tenants["tenant_id"],
                invoice["id"],
            )
            == 0
        )
    finally:
        await admin.close()


async def test_settings_accounts_override_the_chart_fallback(
    invoicing_tenants: dict[str, Any],
) -> None:
    """Dedicated configured accounts receive the GL rows, not the fallback chart."""
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    receivable = await create_account(
        app,
        code="R-7000",
        name="Dedicated receivable",
        root_type="Asset",
        account_type="receivable",
    )
    income = await create_account(app, code="I-7100", name="Dedicated income", root_type="Income")
    tax = await create_account(
        app,
        code="T-7200",
        name="Dedicated tax payable",
        root_type="Liability",
        account_type="tax",
    )
    read = await api_request(app, "GET", "/api/v1/settings/invoicing.InvoiceSettings")
    assert read.status_code == 200, read.text
    settings = read.json()
    patched = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/invoicing.InvoiceSettings",
        json={
            "version": settings["version"],
            "receivable_account": receivable["id"],
            "income_account": income["id"],
            "tax_payable_account": tax["id"],
        },
    )
    assert patched.status_code == 200, patched.text

    invoice = await seed_invoice(
        app,
        INVOICE,
        lines=[{"item": "Widget", "qty": "1", "rate": "100"}],
        tax_rate="10",
    )
    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        rows = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        by_account = {str(row["account"]): row for row in rows}
        assert Decimal(str(by_account[receivable["id"]]["debit"])) == Decimal("110.00")
        assert Decimal(str(by_account[income["id"]]["credit"])) == Decimal("100.00")
        assert Decimal(str(by_account[tax["id"]]["credit"])) == Decimal("10.00")
        # None of the fallback chart accounts received a leg.
        for fallback in ("6000", "6100", "6200"):
            assert str(tenants["accounts"][fallback]) not in by_account
    finally:
        await admin.close()


async def test_configured_group_or_disabled_account_is_refused(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    group = await create_account(
        app, code="G-7300", name="Group income", root_type="Income", is_group=True
    )
    read = await api_request(app, "GET", "/api/v1/settings/invoicing.InvoiceSettings")
    settings = read.json()
    patched = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/invoicing.InvoiceSettings",
        json={"version": settings["version"], "income_account": group["id"]},
    )
    assert patched.status_code == 200, patched.text
    invoice = await seed_invoice(app, INVOICE, lines=[{"item": "Widget", "qty": "1", "rate": "10"}])
    refused = await submit_doc(app, INVOICE, invoice)
    assert refused.status_code == 400, refused.text
    assert "group" in refused.text.lower()

    disabled = await create_account(app, code="D-7400", name="Disabled income", root_type="Income")
    disabled_patch = await patch_doc(app, "accounting.Account", disabled, {"disabled": True})
    assert disabled_patch.status_code == 200, disabled_patch.text
    reread = await api_request(app, "GET", "/api/v1/settings/invoicing.InvoiceSettings")
    updated = await api_request(
        app,
        "PATCH",
        "/api/v1/settings/invoicing.InvoiceSettings",
        json={"version": reread.json()["version"], "income_account": disabled["id"]},
    )
    assert updated.status_code == 200, updated.text
    invoice = await seed_invoice(app, INVOICE, lines=[{"item": "Widget", "qty": "1", "rate": "10"}])
    refused = await submit_doc(app, INVOICE, invoice)
    assert refused.status_code == 400, refused.text
    assert "disabled" in refused.text.lower()


async def test_header_tax_account_overrides_the_settings_default(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    override = await create_account(
        app,
        code="T2-7500",
        name="Override tax payable",
        root_type="Liability",
        account_type="tax",
    )
    invoice = await seed_invoice(
        app,
        INVOICE,
        lines=[{"item": "Widget", "qty": "1", "rate": "100"}],
        tax_rate="10",
        tax_account=override["id"],
    )
    submitted = await submit_doc(app, INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        rows = await fetch_gl(admin, tenants["tenant_id"], INVOICE, invoice["id"])
        by_account = {str(row["account"]): row for row in rows}
        assert Decimal(str(by_account[override["id"]]["credit"])) == Decimal("10.00")
        assert str(tenants["accounts"]["6200"]) not in by_account
    finally:
        await admin.close()
