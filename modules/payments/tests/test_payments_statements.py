"""Bank statement import, matching and reconciliation (issue #61).

CSV import is idempotent by file hash and line fingerprint, matching is
directional and amount-bounded with paid candidates scored by amount,
reference and date, and a matched line is locked. The reconciliation
summary compares the GL bank balance with the statement closing balance.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from payments_helpers import (
    api_request,
    app_for,
    configure_advance,
    create_bank_account,
    create_doc,
    create_payment,
    submit_doc,
)

pytestmark = pytest.mark.db

PAYMENT = "payments.PaymentEntry"
LINE = "payments.BankStatementLine"
STATEMENT = "payments.BankStatement"
SALES = "invoicing.SalesInvoice"

CSV = (
    "Date,Description,Amount,Reference\n"
    "2026-02-15,ACME transfer,50.00,TRX-1\n"
    "2026-02-16,Bank fees,-2.50,FEE-1\n"
)


async def _import(
    app: Any,
    bank_account: str,
    *,
    csv_text: str = CSV,
    statement_date: str = "2026-02-28",
    closing: str = "47.50",
) -> Any:
    return await api_request(
        app,
        "POST",
        "/api/v1/payments/statements/import",
        json={
            "bank_account": bank_account,
            "statement_date": statement_date,
            "opening_balance": "0",
            "closing_balance": closing,
            "csv_text": csv_text,
            "source_file_name": "statement.csv",
            "mapping": {
                "date": "Date",
                "description": "Description",
                "amount": "Amount",
                "reference": "Reference",
            },
        },
    )


async def test_csv_import_is_idempotent_and_keeps_signed_lines(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    first = await _import(app, bank["id"])
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["created"] is True
    assert body["line_count"] == 2
    statement_id = body["statement"]["id"]

    again = await _import(app, bank["id"], statement_date="2026-03-31")
    assert again.status_code == 200, again.text
    repeated = again.json()
    assert repeated["created"] is False
    assert repeated["statement"]["id"] == statement_id
    assert repeated["line_count"] == 2

    lines = await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100&order_by=line_date")
    assert lines.status_code == 200, lines.text
    items = lines.json()["items"]
    assert len(items) == 2
    assert Decimal(items[0]["amount"]) == Decimal("50.00")
    assert Decimal(items[1]["amount"]) == Decimal("-2.50")
    assert all(item["status"] == "Unmatched" for item in items)

    # Identical rows in one file stay distinct through the occurrence hash.
    duplicates = (
        "Date,Description,Amount,Reference\n"
        "2026-02-17,Duplicate,5.00,D\n"
        "2026-02-17,Duplicate,5.00,D\n"
    )
    other_bank = await create_bank_account(
        app, account=tenants["accounts"]["6800"], bank_name="Second Bank"
    )
    duplicate_import = await _import(app, other_bank["id"], csv_text=duplicates, closing="10.00")
    assert duplicate_import.status_code == 200, duplicate_import.text
    assert duplicate_import.json()["line_count"] == 2


async def test_matching_is_directional_bounded_and_locks_the_line(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    assert (await _import(app, bank["id"])).status_code == 200
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="50",
        posting_date="2026-02-15",
        reference="TRX-1",
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text

    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100&order_by=line_date")
    ).json()["items"]
    incoming = next(line for line in lines if Decimal(line["amount"]) == Decimal("50.00"))
    outgoing = next(line for line in lines if Decimal(line["amount"]) < 0)

    reconciliation = await api_request(
        app, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}"
    )
    assert reconciliation.status_code == 200, reconciliation.text
    context = reconciliation.json()
    target = next(line for line in context["lines"] if line["id"] == incoming["id"])
    assert target["suggestions"], target
    assert target["suggestions"][0]["payment_entry"]["id"] == payment["id"]
    assert target["suggestions"][0]["score"] >= 85
    assert context["summary"]["gl_balance"] == "50.00"
    assert context["summary"]["statement_closing_balance"] == "47.50"
    assert context["summary"]["difference"] == "2.50"

    # A withdrawal cannot use the Receive payment.
    wrong = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{outgoing['id']}/match",
        json={"payment_entry": payment["id"]},
    )
    assert wrong.status_code == 400, wrong.text
    assert "withdrawal" in wrong.text.lower()

    matched = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{incoming['id']}/match",
        json={"payment_entry": payment["id"]},
    )
    assert matched.status_code == 200, matched.text
    assert matched.json()["line"]["status"] == "Matched"
    matched_line = matched.json()["line"]

    duplicate = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{incoming['id']}/match",
        json={"payment_entry": payment["id"]},
    )
    assert duplicate.status_code == 400, duplicate.text

    # The matched line is locked against generic edits and deletes.
    locked = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{LINE}/{incoming['id']}",
        json={"version": matched_line["version"], "description": "edited"},
    )
    assert locked.status_code == 400, locked.text
    deleted = await api_request(
        app,
        "DELETE",
        f"/api/v1/resource/{LINE}/{incoming['id']}",
        json={"version": matched_line["version"]},
    )
    assert deleted.status_code == 400, deleted.text

    unmatched = await api_request(
        app, "POST", f"/api/v1/payments/statement-lines/{incoming['id']}/unmatch"
    )
    assert unmatched.status_code == 200, unmatched.text
    assert unmatched.json()["line"]["status"] == "Unmatched"
    reread = await api_request(app, "GET", f"/api/v1/resource/{LINE}/{incoming['id']}")
    assert reread.json()["payment_entry"] is None
    assert reread.json()["description"] == "ACME transfer"


async def test_many_lines_can_settle_one_payment_within_its_amount(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    csv_text = (
        "Date,Description,Amount,Reference\n"
        "2026-02-15,Part one,30.00,P1\n"
        "2026-02-16,Part two,70.00,P2\n"
        "2026-02-17,Too much,1.00,P3\n"
    )
    imported = await _import(app, bank["id"], csv_text=csv_text, closing="101.00")
    assert imported.status_code == 200, imported.text
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="100",
        posting_date="2026-02-15",
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100&order_by=line_date")
    ).json()["items"]
    first, second, third = lines
    for line in (first, second):
        response = await api_request(
            app,
            "POST",
            f"/api/v1/payments/statement-lines/{line['id']}/match",
            json={"payment_entry": payment["id"]},
        )
        assert response.status_code == 200, response.text
    refused = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{third['id']}/match",
        json={"payment_entry": payment["id"]},
    )
    assert refused.status_code == 400, refused.text
    assert "used up" in refused.text.lower() or "fully" in refused.text.lower()


async def test_create_payment_from_line_and_manual_line_entry(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    imported = (await _import(app, bank["id"])).json()
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100&order_by=line_date")
    ).json()["items"]
    incoming = next(line for line in lines if Decimal(line["amount"]) > 0)

    created = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{incoming['id']}/create-payment",
        json={"party": "ACME", "submit": True},
    )
    assert created.status_code == 200, created.text
    payment = created.json()["payment"]
    assert payment["status"] == "Submitted"
    assert Decimal(payment["amount"]) == Decimal("50.00")
    assert payment["party"] == "ACME"

    manual = await create_doc(
        app,
        LINE,
        {
            "bank_account": bank["id"],
            "statement": imported["statement"]["id"],
            "line_date": "2026-02-18",
            "description": "Manual cash deposit",
            "amount": "12.34",
            "currency_code": "USD",
        },
    )
    assert manual["status"] == "Unmatched"
    assert manual["fingerprint"]
    reread = await api_request(app, "GET", f"/api/v1/resource/{LINE}/{manual['id']}")
    assert reread.status_code == 200
    assert reread.json()["description"] == "Manual cash deposit"
