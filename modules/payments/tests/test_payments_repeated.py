"""A payment that is sent again takes effect once (issue #421, ``repeat_safe``)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from erp_core.testing import check_repeated_post
from payments_helpers import (
    admin_dsn,
    api_request,
    app_for,
    configure_advance,
    create_bank_account,
    submitted_invoice,
)
from test_payments_statements import LINE, _import

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
KEY = {"Idempotency-Key": "pay-once"}


def _app(tenants: dict[str, Any], user: str, *roles: str) -> Any:
    return app_for(tenants["users"][user], roles)


async def _pay(app: Any, invoice: dict[str, Any], tenants: dict[str, Any], amount: str) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/payments/invoices/{SALES}/{invoice['id']}/register-payment",
        headers=KEY,
        json={
            "amount": amount,
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
        },
    )


async def _outstanding(app: Any, invoice: dict[str, Any]) -> str:
    response = await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
    outstanding: str = response.json()["outstanding_amount"]
    return outstanding


async def test_a_repeated_payment_gets_the_first_answer(payments_tenants: dict[str, Any]) -> None:
    app = _app(payments_tenants, "admin", "Tenant Admin")
    invoice = await submitted_invoice(app, SALES, amount="100")

    first = await _pay(app, invoice, payments_tenants, "30")
    again = await _pay(app, invoice, payments_tenants, "30")

    assert first.status_code == 200, first.text
    assert "Idempotent-Replay" not in first.headers
    assert again.status_code == 200, again.text
    assert again.headers["Idempotent-Replay"] == "true"
    assert again.json() == first.json()
    assert await _outstanding(app, invoice) == "70.00"


async def test_the_same_key_with_another_amount_is_refused(
    payments_tenants: dict[str, Any],
) -> None:
    app = _app(payments_tenants, "admin", "Tenant Admin")
    invoice = await submitted_invoice(app, SALES, amount="100")
    assert (await _pay(app, invoice, payments_tenants, "30")).status_code == 200

    other = await _pay(app, invoice, payments_tenants, "40")

    assert other.status_code == 422, other.text
    assert [error["field"] for error in other.json()["errors"]] == ["Idempotency-Key"]
    assert await _outstanding(app, invoice) == "70.00"


async def test_a_refused_payment_does_not_use_the_key_up(payments_tenants: dict[str, Any]) -> None:
    app = _app(payments_tenants, "admin", "Tenant Admin")
    invoice = await submitted_invoice(app, SALES, amount="100")
    assert (await _pay(app, invoice, payments_tenants, "-1")).status_code >= 400

    corrected = await _pay(app, invoice, payments_tenants, "30")

    assert corrected.status_code == 200, corrected.text
    assert await _outstanding(app, invoice) == "70.00"


async def test_two_at_the_same_moment_make_one_payment(payments_tenants: dict[str, Any]) -> None:
    app = _app(payments_tenants, "admin", "Tenant Admin")
    invoice = await submitted_invoice(app, SALES, amount="100")

    answers = await asyncio.gather(*(_pay(app, invoice, payments_tenants, "30") for _ in range(2)))

    assert [answer.status_code for answer in answers] == [200, 200]
    assert answers[0].json() == answers[1].json()
    assert await _outstanding(app, invoice) == "70.00"


async def test_a_repeat_needs_the_right_to_pay_as_well(payments_tenants: dict[str, Any]) -> None:
    app = _app(payments_tenants, "admin", "Tenant Admin")
    invoice = await submitted_invoice(app, SALES, amount="100")
    assert (await _pay(app, invoice, payments_tenants, "30")).status_code == 200

    without = _app(payments_tenants, "admin", "Visitor")

    assert (await _pay(without, invoice, payments_tenants, "30")).status_code == 403


async def test_a_repeated_payment_shows_only_what_may_be_read(
    payments_tenants: dict[str, Any],
) -> None:
    app = _app(payments_tenants, "admin", "Tenant Admin")
    invoice = await submitted_invoice(app, SALES, amount="100")
    answer = await check_repeated_post(
        app,
        f"/api/v1/payments/invoices/{SALES}/{invoice['id']}/register-payment",
        {
            "amount": "30",
            "posting_date": "2026-02-15",
            "payment_account": str(payments_tenants["accounts"]["6700"]),
        },
        dsn=admin_dsn(),
        member=payments_tenants["users"]["admin"],
        entities=("payments.PaymentEntry", SALES),
    )
    assert answer["invoice"]["outstanding_amount"] == "70.00"
    assert await _outstanding(app, invoice) == "70.00"


async def test_one_payment_from_a_statement_line(payments_tenants: dict[str, Any]) -> None:
    app = _app(payments_tenants, "admin", "Tenant Admin")
    bank = await create_bank_account(app, account=payments_tenants["accounts"]["6700"])
    await configure_advance(app, payments_tenants["accounts"]["6800"])
    await _import(app, bank["id"])
    lines = await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")
    incoming = next(line for line in lines.json()["items"] if float(line["amount"]) > 0)
    answer = await check_repeated_post(
        app,
        f"/api/v1/payments/statement-lines/{incoming['id']}/create-payment",
        {"party": "ACME"},
        dsn=admin_dsn(),
        member=payments_tenants["users"]["admin"],
        entities=("payments.PaymentEntry", LINE),
    )
    assert answer["line"]["payment_entry"] == answer["payment"]["id"]
