"""Payments and reconciliation permissions (issue #61, ARCHITECTURE.md §15)."""

from __future__ import annotations

from typing import Any

import pytest
from payments_helpers import (
    api_request,
    app_for,
    cancel_doc,
    configure_advance,
    create_bank_account,
    create_payment,
    patch_doc,
    submit_doc,
)

pytestmark = pytest.mark.db

PAYMENT = "payments.PaymentEntry"
BANK = "payments.BankAccount"
STATEMENT = "payments.BankStatement"
SETTINGS = "payments.PaymentSettings"


def _apps(tenants: dict[str, Any]) -> dict[str, Any]:
    users = tenants["users"]
    return {
        "admin": app_for(users["admin"], ("Tenant Admin",)),
        "clerk": app_for(users["clerk"], ("Payments User", "Accounts User", "Invoicing User")),
        "manager": app_for(
            users["manager"], ("Payments Manager", "Accounts Manager", "Invoicing Manager")
        ),
        "reconciler": app_for(
            users["reconciler"], ("Bank Reconciliation", "Accounts User", "Invoicing User")
        ),
        "visitor": app_for(users["visitor"], ("Visitor",)),
    }


async def test_payments_user_edits_own_drafts_and_cannot_cancel(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    apps = _apps(tenants)
    await configure_advance(apps["admin"], tenants["accounts"]["6800"])
    own = await create_payment(
        apps["clerk"], payment_account=tenants["accounts"]["6700"], amount="10"
    )
    patched = await patch_doc(apps["clerk"], PAYMENT, own, {"reference": "mine"})
    assert patched.status_code == 200, patched.text
    foreign = await create_payment(
        apps["admin"], payment_account=tenants["accounts"]["6700"], amount="10"
    )
    denied = await patch_doc(apps["clerk"], PAYMENT, foreign, {"reference": "not mine"})
    assert denied.status_code == 403, denied.text
    managed = await patch_doc(apps["manager"], PAYMENT, foreign, {"reference": "manager"})
    assert managed.status_code == 200, managed.text

    submitted = await submit_doc(apps["clerk"], PAYMENT, patched.json())
    assert submitted.status_code == 200, submitted.text
    cancel_denied = await cancel_doc(apps["clerk"], PAYMENT, submitted.json())
    assert cancel_denied.status_code == 403, cancel_denied.text
    cancelled = await cancel_doc(apps["manager"], PAYMENT, submitted.json())
    assert cancelled.status_code == 200, cancelled.text


async def test_visitor_has_no_payment_access(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    apps = _apps(tenants)
    created = await create_payment(
        apps["admin"], payment_account=tenants["accounts"]["6700"], amount="10"
    )
    read = await api_request(apps["visitor"], "GET", f"/api/v1/resource/{PAYMENT}/{created['id']}")
    assert read.status_code == 403, read.text
    denied = await api_request(
        apps["visitor"],
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
            "amount": "10",
            "currency_code": "USD",
        },
    )
    assert denied.status_code == 403, denied.text


async def test_reconciliation_role_manages_statements_but_not_payments(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    apps = _apps(tenants)
    bank = await create_bank_account(apps["reconciler"], account=tenants["accounts"]["6700"])
    assert bank["id"]
    imported = await api_request(
        apps["reconciler"],
        "POST",
        "/api/v1/payments/statements/import",
        json={
            "bank_account": bank["id"],
            "statement_date": "2026-02-28",
            "opening_balance": "0",
            "closing_balance": "10",
            "csv_text": "Date,Description,Amount\n2026-02-15,Deposit,10.00\n",
            "mapping": {"date": "Date", "description": "Description", "amount": "Amount"},
        },
    )
    assert imported.status_code == 200, imported.text

    payment = await create_payment(
        apps["admin"], payment_account=tenants["accounts"]["6700"], amount="10"
    )
    read = await api_request(
        apps["reconciler"], "GET", f"/api/v1/resource/{PAYMENT}/{payment['id']}"
    )
    assert read.status_code == 200, read.text
    denied = await api_request(
        apps["reconciler"],
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Receive",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
            "amount": "10",
            "currency_code": "USD",
        },
    )
    assert denied.status_code == 403, denied.text


async def test_payment_settings_are_manager_only_to_write(
    payments_tenants: dict[str, Any],
) -> None:
    apps = _apps(payments_tenants)
    read = await api_request(apps["clerk"], "GET", f"/api/v1/settings/{SETTINGS}")
    assert read.status_code == 200, read.text
    settings = read.json()
    denied = await api_request(
        apps["clerk"],
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={
            "version": settings["version"],
            "advance_account": str(payments_tenants["accounts"]["6800"]),
        },
    )
    assert denied.status_code == 403, denied.text
    allowed = await api_request(
        apps["manager"],
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={
            "version": settings["version"],
            "advance_account": str(payments_tenants["accounts"]["6800"]),
        },
    )
    assert allowed.status_code == 200, allowed.text
