"""Payments tenant isolation (issue #61, ARCHITECTURE.md §5)."""

from __future__ import annotations

from typing import Any

import pytest
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    configure_advance,
    connect_admin,
    create_bank_account,
    create_payment,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PAYMENT = "payments.PaymentEntry"
BANK = "payments.BankAccount"
LINE = "payments.BankStatementLine"
STATEMENT = "payments.BankStatement"


def _apps(tenants: dict[str, Any]) -> tuple[Any, Any]:
    return (
        app_for(tenants["users"]["admin"], ("Tenant Admin",)),
        app_for(tenants["other"], ("Tenant Admin",)),
    )


async def test_foreign_invoice_and_bank_ids_never_leak(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    ours, theirs = _apps(tenants)
    foreign_invoice = await submitted_invoice(theirs, SALES, amount="100")
    response = await api_request(
        ours,
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
            "amount": "100",
            "currency_code": "USD",
            "allocations": [
                allocation(foreign_invoice, invoice_type="Sales Invoice", amount="100")
            ],
        },
    )
    assert response.status_code == 400, response.text

    foreign_bank = await create_bank_account(
        theirs, account=tenants["other_accounts"]["6700"], bank_name="Their bank"
    )
    read = await api_request(ours, "GET", f"/api/v1/resource/{BANK}/{foreign_bank['id']}")
    assert read.status_code == 404, read.text
    await configure_advance(theirs, tenants["other_accounts"]["6800"])
    foreign_payment = await create_payment(
        theirs,
        payment_account=tenants["other_accounts"]["6700"],
        amount="10",
    )
    submitted = await submit_doc(theirs, PAYMENT, foreign_payment)
    assert submitted.status_code == 200, submitted.text
    cancel = await api_request(
        ours,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{foreign_payment['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancel.status_code == 404, cancel.text
    listed = await api_request(ours, "GET", f"/api/v1/resource/{PAYMENT}?limit=100")
    assert foreign_payment["id"] not in {item["id"] for item in listed.json()["items"]}


async def test_ledger_rows_stay_tenant_scoped(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    ours, _theirs = _apps(tenants)
    await configure_advance(ours, tenants["accounts"]["6800"])
    payment = await create_payment(ours, payment_account=tenants["accounts"]["6700"], amount="10")
    submitted = await submit_doc(ours, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        ours_count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_entity = $2",
            tenants["tenant_id"],
            PAYMENT,
        )
        theirs_count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_entity = $2",
            tenants["other"]["tenant_id"],
            PAYMENT,
        )
        assert ours_count == 2
        assert theirs_count == 0
    finally:
        await admin.close()


async def test_foreign_statement_and_line_are_404(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    ours, theirs = _apps(tenants)
    bank = await create_bank_account(theirs, account=tenants["other_accounts"]["6700"])
    imported = await api_request(
        theirs,
        "POST",
        "/api/v1/payments/statements/import",
        json={
            "bank_account": bank["id"],
            "statement_date": "2026-02-28",
            "opening_balance": "0",
            "closing_balance": "10",
            "csv_text": "Date,Description,Amount\n2026-02-15,Their line,10.00\n",
            "mapping": {"date": "Date", "description": "Description", "amount": "Amount"},
        },
    )
    assert imported.status_code == 200, imported.text
    statement_id = imported.json()["statement"]["id"]
    line = (
        await api_request(
            theirs, "GET", f"/api/v1/resource/{LINE}?limit=10&statement={statement_id}"
        )
    ).json()["items"][0]
    assert (
        await api_request(ours, "GET", f"/api/v1/resource/{STATEMENT}/{statement_id}")
    ).status_code == 404
    assert (
        await api_request(ours, "GET", f"/api/v1/resource/{LINE}/{line['id']}")
    ).status_code == 404
    match = await api_request(
        ours,
        "POST",
        f"/api/v1/payments/statement-lines/{line['id']}/unmatch",
    )
    assert match.status_code == 404, match.text
