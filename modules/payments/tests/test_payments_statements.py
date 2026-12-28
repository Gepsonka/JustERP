"""Bank statement import, matching and reconciliation (issue #61).

CSV import is idempotent by file hash and line fingerprint, matching is
directional and amount-bounded with paid candidates scored by amount,
reference and date, and a matched line is locked. The reconciliation
summary compares the GL bank balance with the statement closing balance.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.data import WriteEvent, write_hooks
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    configure_advance,
    connect_admin,
    create_bank_account,
    create_doc,
    create_payment,
    seed_invoice,
    submit_doc,
    submitted_invoice,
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
    opening: str = "0",
    decimal_sign: str = ".",
    delimiter: str = ",",
    zone: str = "UTC",
) -> Any:
    return await api_request(
        app,
        "POST",
        "/api/v1/payments/statements/import",
        json={
            "bank_account": bank_account,
            "statement_date": statement_date,
            "opening_balance": opening,
            "closing_balance": closing,
            "csv_text": csv_text,
            "decimal_sign": decimal_sign,
            "delimiter": delimiter,
            "source_file_name": "statement.csv",
            "mapping": {
                "date": "Date",
                "description": "Description",
                "amount": "Amount",
                "reference": "Reference",
            },
        },
        headers={"Time-Zone": zone},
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
    imported_at = datetime.fromisoformat(body["statement"]["imported_at"])
    assert abs(datetime.now(UTC) - imported_at) < timedelta(minutes=5)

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


def _required(response: Any) -> list[str]:
    """The fields the answer says are required."""
    assert response.status_code == 422, response.text
    errors = response.json()["errors"]
    assert {error["code"] for error in errors} == {"required"}
    return [error["field"] for error in errors]


async def test_a_needed_field_is_named_and_a_computed_one_is_not_asked_for(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    statement = {"bank_account": bank["id"], "statement_date": "2026-03-01"}
    left_out = await api_request(app, "POST", f"/api/v1/resource/{STATEMENT}", json=statement)
    assert _required(left_out) == ["closing_balance", "opening_balance"]
    stored = await create_doc(
        app, STATEMENT, {**statement, "opening_balance": "0", "closing_balance": "5"}
    )
    for entity, document in (("payments.BankAccount", bank), (STATEMENT, stored)):
        for empty in (None, " "):
            refused = await api_request(
                app,
                "PATCH",
                f"/api/v1/resource/{entity}/{document['id']}",
                json={"version": document["version"], "currency_code": empty},
            )
            assert _required(refused) == ["currency_code"]

    line = await create_doc(
        app,
        LINE,
        {
            "bank_account": bank["id"],
            "statement": stored["id"],
            "line_date": "2026-03-01",
            "description": "Fee",
            "amount": "5",
        },
    )
    assert line["fingerprint"]
    meta = await api_request(app, "GET", f"/api/v1/meta/{LINE}")
    [field] = [f for f in meta.json()["fields"] if f["name"] == "fingerprint"]
    assert (field["required"], field["needs_value"]) == (False, False)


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
    assert "a matched line is locked" in deleted.text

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
        json={"party": "ACME"},
    )
    assert created.status_code == 200, created.text
    payment = created.json()["payment"]
    assert payment["status"] == "Submitted"
    assert Decimal(payment["amount"]) == Decimal("50.00")
    assert payment["party"] == "ACME"
    matched_line = created.json()["line"]
    assert matched_line["status"] == "Matched"
    assert matched_line["payment_entry"] == payment["id"]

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


async def test_import_normalizes_line_endings_and_parallel_reimports(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    first = await _import(app, bank["id"])
    assert first.status_code == 200, first.text
    statement_id = first.json()["statement"]["id"]

    crlf = await _import(app, bank["id"], csv_text=CSV.replace("\n", "\r\n"))
    assert crlf.status_code == 200, crlf.text
    assert crlf.json()["created"] is False
    assert crlf.json()["statement"]["id"] == statement_id

    parallel = await asyncio.wait_for(
        asyncio.gather(*[_import(app, bank["id"]) for _ in range(4)]), timeout=30
    )
    assert all(response.status_code == 200 for response in parallel), [
        response.text for response in parallel
    ]
    assert {response.json()["statement"]["id"] for response in parallel} == {statement_id}
    lines = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")).json()["items"]
    assert len(lines) == 2


async def test_overlapping_reexport_skips_lines_already_imported(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    first_csv = "Date,Description,Amount,Reference\n2026-02-15,Overlap,10.00,OV-1\n"
    second_csv = (
        "Date,Description,Amount,Reference\n"
        "2026-02-15,Overlap,10.00,OV-1\n"
        "2026-02-16,New line,20.00,OV-2\n"
    )
    first = await _import(app, bank["id"], csv_text=first_csv, closing="10.00")
    assert first.status_code == 200, first.text
    second = await _import(
        app, bank["id"], csv_text=second_csv, statement_date="2026-03-31", closing="30.00"
    )
    assert second.status_code == 200, second.text
    assert second.json()["created"] is True
    assert second.json()["line_count"] == 1
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100&order_by=line_date")
    ).json()["items"]
    assert [line["description"] for line in lines] == ["Overlap", "New line"]


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Pacific/Pago_Pago"])
async def test_the_dates_of_a_statement_are_the_bank_s_in_every_zone(
    payments_tenants: dict[str, Any], zone: str
) -> None:
    """A day without a time never moves, unlike a time in an import (issue #538)."""
    app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=payments_tenants["accounts"]["6700"])
    answer = await _import(app, bank["id"], zone=zone)
    assert answer.status_code == 200, answer.text
    assert answer.json()["statement"]["statement_date"] == "2026-02-28"
    path = f"/api/v1/resource/{LINE}?limit=100&order_by=line_date"
    lines = (await api_request(app, "GET", path, headers={"Time-Zone": zone})).json()["items"]
    assert [line["line_date"] for line in lines] == ["2026-02-15", "2026-02-16"]


async def test_import_uses_explicit_money_separators_and_currency_places(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    csv_text = (
        "Date;Description;Amount;Reference\n"
        "2026-02-15;European amount;1.234,56;EU-1\n"
        "2026-02-16;Negative;(2,50);EU-2\n"
    )
    response = await _import(
        app,
        bank["id"],
        csv_text=csv_text,
        decimal_sign=",",
        delimiter=";",
    )
    assert response.status_code == 200, response.text
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100&order_by=line_date")
    ).json()["items"]
    assert [Decimal(line["amount"]) for line in lines] == [Decimal("1234.56"), Decimal("-2.50")]

    refused = await _import(app, bank["id"], csv_text=csv_text)
    assert refused.status_code == 400, refused.text
    refused = await _import(app, bank["id"], csv_text=csv_text, delimiter=";")
    assert refused.status_code == 400, refused.text
    # One sentence for the person, and nothing beside it that the dialog would add.
    assert refused.json()["detail"].startswith(
        "Nothing was imported. “1.234,56” in row 2 can't be read as an amount."
    )
    assert not refused.json().get("errors")


async def test_matching_is_atomic_for_lines_and_payments(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    csv_text = "Date,Description,Amount,Reference\n2026-02-15,One,30.00,A\n2026-02-16,Two,30.00,B\n"
    imported = await _import(app, bank["id"], csv_text=csv_text, closing="60.00")
    assert imported.status_code == 200, imported.text
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=10&order_by=line_date")
    ).json()["items"]
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="50",
        posting_date="2026-02-15",
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    responses = await asyncio.wait_for(
        asyncio.gather(
            *[
                api_request(
                    app,
                    "POST",
                    f"/api/v1/payments/statement-lines/{line['id']}/match",
                    json={"payment_entry": payment["id"]},
                )
                for line in lines
            ]
        ),
        timeout=30,
    )
    assert sorted(response.status_code for response in responses) == [200, 400], [
        response.text for response in responses
    ]
    matched = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=10")).json()["items"]
    total = sum((Decimal(line["matched_amount"]) for line in matched), Decimal(0))
    assert total <= Decimal("50.00")

    second_csv = "Date,Description,Amount,Reference\n2026-02-17,Single,50.00,C\n"
    await _import(app, bank["id"], csv_text=second_csv, statement_date="2026-04-30")
    single = next(
        line
        for line in (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")).json()[
            "items"
        ]
        if line["reference"] == "C"
    )
    first_payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="50",
        posting_date="2026-02-17",
    )
    second_payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="50",
        posting_date="2026-02-17",
    )
    for draft in (first_payment, second_payment):
        submitted = await submit_doc(app, PAYMENT, draft)
        assert submitted.status_code == 200, submitted.text
    responses = await asyncio.wait_for(
        asyncio.gather(
            *[
                api_request(
                    app,
                    "POST",
                    f"/api/v1/payments/statement-lines/{single['id']}/match",
                    json={"payment_entry": draft["id"]},
                )
                for draft in (first_payment, second_payment)
            ]
        ),
        timeout=30,
    )
    assert sorted(response.status_code for response in responses) == [200, 400], [
        response.text for response in responses
    ]


async def test_match_rejections(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(tenants["other"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    imported = await _import(
        app,
        bank["id"],
        csv_text=(
            "Date,Description,Amount,Reference\n"
            "2026-02-15,One,50.00,A\n"
            "2026-02-16,Two,50.00,B\n"
            "2026-02-17,Three,50.00,C\n"
            "2026-02-18,Four,50.00,D\n"
        ),
        closing="200.00",
    )
    assert imported.status_code == 200, imported.text
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=10&order_by=line_date")
    ).json()["items"]
    draft = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], bank_account=bank["id"], amount="50"
    )
    refused_draft = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{lines[0]['id']}/match",
        json={"payment_entry": draft["id"]},
    )
    assert refused_draft.status_code == 400, refused_draft.text
    assert "not submitted" in refused_draft.text.lower()

    submitted = await submit_doc(app, PAYMENT, draft)
    assert submitted.status_code == 200, submitted.text
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{draft['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    refused_cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{lines[1]['id']}/match",
        json={"payment_entry": draft["id"]},
    )
    assert refused_cancelled.status_code == 400, refused_cancelled.text

    other_bank = await create_bank_account(
        app, account=tenants["accounts"]["6701"], bank_name="Other bank"
    )
    wrong_bank = await create_payment(
        app,
        payment_account=tenants["accounts"]["6701"],
        bank_account=other_bank["id"],
        amount="50",
    )
    submitted_wrong_bank = await submit_doc(app, PAYMENT, wrong_bank)
    assert submitted_wrong_bank.status_code == 200, submitted_wrong_bank.text
    refused_bank = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{lines[2]['id']}/match",
        json={"payment_entry": wrong_bank["id"]},
    )
    assert refused_bank.status_code == 400, refused_bank.text
    assert "bank account" in refused_bank.text.lower()

    wrong_currency = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="50",
        currency="EUR",
        exchange_rate="1.1",
    )
    submitted_wrong_currency = await submit_doc(app, PAYMENT, wrong_currency)
    assert submitted_wrong_currency.status_code == 200, submitted_wrong_currency.text
    refused_currency = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{lines[3]['id']}/match",
        json={"payment_entry": wrong_currency["id"]},
    )
    assert refused_currency.status_code == 400, refused_currency.text
    assert "currenc" in refused_currency.text.lower()

    wrong_direction = await create_payment(
        app,
        payment_type="Pay",
        party="ACME",
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="50",
        posting_date="2026-02-15",
    )
    submitted_wrong_direction = await submit_doc(app, PAYMENT, wrong_direction)
    assert submitted_wrong_direction.status_code == 200, submitted_wrong_direction.text
    refused_direction = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{lines[3]['id']}/match",
        json={"payment_entry": wrong_direction["id"]},
    )
    assert refused_direction.status_code == 400, refused_direction.text
    assert "deposit" in refused_direction.text.lower()

    foreign_payment = await create_payment(
        theirs, payment_account=tenants["other_accounts"]["6700"], amount="10"
    )
    foreign = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{lines[3]['id']}/match",
        json={"payment_entry": foreign_payment["id"]},
    )
    assert foreign.status_code == 404, foreign.text

    foreign_bank = await create_bank_account(
        theirs, account=tenants["other_accounts"]["6700"], bank_name="Their bank"
    )
    foreign_reconciliation = await api_request(
        app, "GET", f"/api/v1/payments/reconciliation?bank_account={foreign_bank['id']}"
    )
    assert foreign_reconciliation.status_code == 404, foreign_reconciliation.text


async def test_cancelling_a_matched_payment_is_refused_and_races_safely(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    imported = await _import(
        app,
        bank["id"],
        csv_text=(
            "Date,Description,Amount,Reference\n"
            "2026-02-15,Matched,50.00,A\n"
            "2026-02-16,Race,30.00,B\n"
        ),
        closing="80.00",
    )
    assert imported.status_code == 200, imported.text
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=10&order_by=line_date")
    ).json()["items"]
    payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], bank_account=bank["id"], amount="50"
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    matched = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{lines[0]['id']}/match",
        json={"payment_entry": payment["id"]},
    )
    assert matched.status_code == 200, matched.text
    refused = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert refused.status_code == 400, refused.text
    assert "un-match" in refused.text.lower()
    await api_request(app, "POST", f"/api/v1/payments/statement-lines/{lines[0]['id']}/unmatch")
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text

    race_payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], bank_account=bank["id"], amount="30"
    )
    submitted_race = await submit_doc(app, PAYMENT, race_payment)
    assert submitted_race.status_code == 200, submitted_race.text
    match_response, cancel_response = await asyncio.wait_for(
        asyncio.gather(
            api_request(
                app,
                "POST",
                f"/api/v1/payments/statement-lines/{lines[1]['id']}/match",
                json={"payment_entry": race_payment["id"]},
            ),
            api_request(
                app,
                "POST",
                f"/api/v1/resource/{PAYMENT}/{race_payment['id']}/actions/cancel",
                json={"version": submitted_race.json()["version"]},
            ),
        ),
        timeout=30,
    )
    reread = await api_request(app, "GET", f"/api/v1/resource/{LINE}/{lines[1]['id']}")
    line_doc = reread.json()
    if cancel_response.status_code == 200:
        assert line_doc["payment_entry"] is None
        assert match_response.status_code in (400, 404)
    else:
        assert match_response.status_code == 200
        assert cancel_response.status_code == 400
        assert line_doc["status"] == "Matched"


async def test_payments_user_reads_reconciliation_but_cannot_reconcile(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    admin = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    clerk = app_for(tenants["users"]["clerk"], ("Payments User",))
    bank = await create_bank_account(admin, account=tenants["accounts"]["6700"])
    imported = await _import(admin, bank["id"])
    statement_id = imported.json()["statement"]["id"]
    read = await api_request(
        clerk, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}"
    )
    assert read.status_code == 200, read.text
    import_denied = await _import(clerk, bank["id"], csv_text=CSV + "2026-02-18,Extra,1.00,X\n")
    assert import_denied.status_code == 403, import_denied.text
    line = (
        await api_request(admin, "GET", f"/api/v1/resource/{LINE}?limit=1&statement={statement_id}")
    ).json()["items"][0]
    match_denied = await api_request(
        clerk,
        "POST",
        f"/api/v1/payments/statement-lines/{line['id']}/unmatch",
    )
    assert match_denied.status_code == 403, match_denied.text
    create_denied = await api_request(
        clerk,
        "POST",
        f"/api/v1/payments/statement-lines/{line['id']}/create-payment",
        json={"party": "ACME"},
    )
    assert create_denied.status_code == 403, create_denied.text


def test_match_score_components_and_date_window() -> None:
    from erp_payments.matching import (
        DATE_WINDOW_DAYS,
        SCORE_DATE_BASE,
        SCORE_DATE_STEP,
        SCORE_EXACT_AMOUNT,
        SCORE_PARTIAL_AMOUNT,
        SCORE_REFERENCE,
        match_score,
    )

    payment = {
        "amount": "50.00",
        "payment_type": "Receive",
        "reference": "TRX-1",
        "posting_date": "2026-02-15",
    }
    exact = match_score(
        line_date=date(2026, 2, 15),
        line_amount=Decimal("50.00"),
        line_reference="trx-1",
        payment=payment,
        matched_amount=Decimal(0),
    )
    assert exact == SCORE_EXACT_AMOUNT + SCORE_REFERENCE + SCORE_DATE_BASE
    partial = match_score(
        line_date=date(2026, 2, 15),
        line_amount=Decimal("20.00"),
        line_reference=None,
        payment=payment,
        matched_amount=Decimal(0),
    )
    assert partial == SCORE_PARTIAL_AMOUNT + SCORE_DATE_BASE
    older = match_score(
        line_date=date(2026, 2, 18),
        line_amount=Decimal("50.00"),
        line_reference=None,
        payment=payment,
        matched_amount=Decimal(0),
    )
    assert older == SCORE_EXACT_AMOUNT + SCORE_DATE_BASE - 3 * SCORE_DATE_STEP
    assert (
        match_score(
            line_date=date(2026, 2, 15 + DATE_WINDOW_DAYS + 1),
            line_amount=Decimal("50.00"),
            line_reference=None,
            payment=payment,
            matched_amount=Decimal(0),
        )
        is None
    )


async def test_reconciliation_uses_the_statement_date_and_bank_currency(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        SALES,
        posting_date="2026-02-10",
        currency="KWD",
        lines=[{"item": "Service", "qty": "1", "rate": "100", "tax_rate": "0"}],
        exchange_rate="2.48",
    )
    submitted_invoice = await submit_doc(app, SALES, invoice)
    assert submitted_invoice.status_code == 200, submitted_invoice.text
    bank = await create_bank_account(
        app, account=tenants["accounts"]["6700"], bank_name="KWD bank", currency="KWD"
    )
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="100",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate="2.48",
        allocations=[
            allocation(submitted_invoice.json(), invoice_type="Sales Invoice", amount="100")
        ],
    )
    submitted_payment = await submit_doc(app, PAYMENT, payment)
    assert submitted_payment.status_code == 200, submitted_payment.text
    later_invoice = await seed_invoice(
        app,
        SALES,
        posting_date="2026-02-22",
        currency="KWD",
        lines=[{"item": "Service", "qty": "1", "rate": "100", "tax_rate": "0"}],
        exchange_rate="2.48",
    )
    later_submitted = await submit_doc(app, SALES, later_invoice)
    assert later_submitted.status_code == 200, later_submitted.text
    later_payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="100",
        currency="KWD",
        posting_date="2026-02-25",
        exchange_rate="2.48",
        allocations=[
            allocation(later_submitted.json(), invoice_type="Sales Invoice", amount="100")
        ],
    )
    later_submitted_payment = await submit_doc(app, PAYMENT, later_payment)
    assert later_submitted_payment.status_code == 200, later_submitted_payment.text
    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-15,Deposit,100.00,KWD-1\n",
        statement_date="2026-02-20",
        closing="100",
    )
    assert imported.status_code == 200, imported.text
    context = (
        await api_request(app, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}")
    ).json()
    summary = context["summary"]
    assert summary["as_of"] == "2026-02-20"
    assert summary["currency_code"] == "KWD"
    assert summary["places"] == 3
    assert summary["gl_balance"] == "100.000"
    assert summary["statement_closing_balance"] == "100.000"
    assert summary["difference"] == "0.000"


async def test_suggestions_sort_exact_before_partial(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_advance(app, tenants["accounts"]["6800"])
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-15,Candidate,50.00,REF\n",
        closing="50.00",
    )
    assert imported.status_code == 200, imported.text
    exact = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="50",
        posting_date="2026-02-15",
    )
    partial = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="60",
        posting_date="2026-02-15",
    )
    for payment in (exact, partial):
        submitted = await submit_doc(app, PAYMENT, payment)
        assert submitted.status_code == 200, submitted.text
    context = (
        await api_request(app, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}")
    ).json()
    suggestions = context["lines"][0]["suggestions"]
    assert [item["payment_entry"]["id"] for item in suggestions] == [
        exact["id"],
        partial["id"],
    ]


async def test_statement_import_defaults_a_blank_opening_balance_to_zero(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    base = {
        "bank_account": bank["id"],
        "statement_date": "2026-02-28",
        "closing_balance": "10",
        "csv_text": "Date,Description,Amount\n2026-02-15,Opening,10.00\n",
        "mapping": {"date": "Date", "description": "Description", "amount": "Amount"},
    }
    omitted = await api_request(app, "POST", "/api/v1/payments/statements/import", json=base)
    assert omitted.status_code == 200, omitted.text
    assert Decimal(omitted.json()["statement"]["opening_balance"]) == Decimal(0)
    nulled = await api_request(
        app,
        "POST",
        "/api/v1/payments/statements/import",
        json={**base, "opening_balance": None, "statement_date": "2026-03-31"},
    )
    assert nulled.status_code == 200, nulled.text
    assert Decimal(nulled.json()["statement"]["opening_balance"]) == Decimal(0)


async def test_an_import_with_the_wrong_dates_can_be_made_good(
    payments_tenants: dict[str, Any],
) -> None:
    """The way that the dialog describes when the file was imported before."""
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    body = {
        "bank_account": bank["id"],
        "statement_date": "2026-04-30",
        "closing_balance": "12",
        "csv_text": "Date;Description;Amount\n03.04.2026;A;5,00\n05.04.2026;B;7,00\n",
        "mapping": {"date": "Date", "description": "Description", "amount": "Amount"},
    }

    async def imported(**settings: str) -> Any:
        return await api_request(
            app, "POST", "/api/v1/payments/statements/import", json={**body, **settings}
        )

    async def lines() -> list[dict[str, Any]]:
        listed = await api_request(app, "GET", f"/api/v1/resource/{LINE}?order_by=line_date")
        found: list[dict[str, Any]] = listed.json()["items"]
        return found

    undecided = await imported()
    assert undecided.status_code == 400, undecided.text
    assert undecided.json()["detail"].startswith("Nothing was imported. “03.04.2026” in row 2")
    assert await lines() == []
    wrong = await imported(date_order="mdy")
    assert wrong.json()["created"] is True, wrong.text
    assert [line["line_date"] for line in await lines()] == ["2026-03-04", "2026-05-04"]
    again = await imported(date_order="dmy")
    assert again.json()["created"] is False
    assert [line["line_date"] for line in await lines()] == ["2026-03-04", "2026-05-04"]

    statement = again.json()["statement"]
    for entity, document in (
        *((LINE, line) for line in await lines()),
        ("payments.BankStatement", statement),
    ):
        path = f"/api/v1/resource/{entity}/{document['id']}"
        gone = await api_request(app, "DELETE", path, json={"version": document["version"]})
        assert gone.status_code in (200, 204), gone.text
    right = await imported(date_order="dmy")
    assert right.json()["created"] is True, right.text
    assert [line["line_date"] for line in await lines()] == ["2026-04-03", "2026-04-05"]


async def test_fingerprint_keeps_lines_that_differ_in_one_field(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    csv_text = (
        "Date,Description,Amount,Reference\n"
        "2026-02-15,Same,10.00,REF\n"
        "2026-02-16,Same,10.00,REF\n"
        "2026-02-15,Same,11.00,REF\n"
        "2026-02-15,Same,10.00,REF-2\n"
    )
    imported = await _import(app, bank["id"], csv_text=csv_text, closing="41.00")
    assert imported.status_code == 200, imported.text
    assert imported.json()["line_count"] == 4
    lines = (
        await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100&order_by=line_date")
    ).json()["items"]
    assert len(lines) == 4


async def test_match_waits_for_the_payment_row_lock(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-15,Locked,50.00,L1\n",
        closing="50.00",
    )
    assert imported.status_code == 200, imported.text
    line = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=1")).json()["items"][0]
    payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], bank_account=bank["id"], amount="50"
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    transaction = admin.transaction()
    await transaction.start()
    try:
        await admin.fetchrow(
            "SELECT id FROM payments.payment_entry WHERE id = $1 FOR UPDATE",
            UUID(payment["id"]),
        )
        task = asyncio.create_task(
            api_request(
                app,
                "POST",
                f"/api/v1/payments/statement-lines/{line['id']}/match",
                json={"payment_entry": payment["id"]},
            )
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.75)
        assert not task.done(), "match must wait for the payment row lock"
    finally:
        await transaction.rollback()
        await admin.close()
    response = await asyncio.wait_for(task, timeout=15)
    assert response.status_code == 200, response.text


async def test_cancel_waits_for_the_matched_line_lock(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-15,Locked,50.00,L2\n",
        closing="50.00",
    )
    assert imported.status_code == 200, imported.text
    line = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=1")).json()["items"][0]
    payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], bank_account=bank["id"], amount="50"
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    matched = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{line['id']}/match",
        json={"payment_entry": payment["id"]},
    )
    assert matched.status_code == 200, matched.text
    admin = await connect_admin()
    transaction = admin.transaction()
    await transaction.start()
    try:
        await admin.fetchrow(
            "SELECT id FROM payments.bank_statement_line WHERE id = $1 FOR UPDATE",
            UUID(line["id"]),
        )
        task = asyncio.create_task(
            api_request(
                app,
                "POST",
                f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/cancel",
                json={"version": submitted.json()["version"]},
            )
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.75)
        assert not task.done(), "cancel must wait for the matched line lock"
    finally:
        await transaction.rollback()
        await admin.close()
    response = await asyncio.wait_for(task, timeout=15)
    assert response.status_code == 400, response.text


async def test_import_rejects_inactive_bank_account(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(
        app, account=tenants["accounts"]["6700"], bank_name="Inactive", active=False
    )
    response = await _import(app, bank["id"])
    assert response.status_code == 400, response.text
    assert "inactive" in response.text.lower()


async def test_import_hash_covers_content_and_parallel_overlaps_share_lines(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    first_csv = "Date,Description,Amount,Reference\n2026-02-15,Shared,10.00,A\n"
    second_csv = (
        "Date,Description,Amount,Reference\n2026-02-15,Shared,10.00,A\n2026-02-16,New,20.00,B\n"
    )
    first = await _import(app, bank["id"], csv_text=first_csv, closing="10.00")
    assert first.status_code == 200, first.text
    changed = await _import(
        app,
        bank["id"],
        csv_text=first_csv.replace("Shared", "Changed"),
        statement_date="2026-03-01",
        closing="10.00",
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["created"] is True

    other_bank = await create_bank_account(
        app, account=tenants["accounts"]["6701"], bank_name="Parallel"
    )
    responses = await asyncio.wait_for(
        asyncio.gather(
            _import(app, other_bank["id"], csv_text=first_csv, closing="10.00"),
            _import(app, other_bank["id"], csv_text=second_csv, closing="30.00"),
        ),
        timeout=30,
    )
    assert all(response.status_code == 200 for response in responses), [
        response.text for response in responses
    ]
    lines = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")).json()["items"]
    own_lines = [line for line in lines if line["bank_account"] == other_bank["id"]]
    assert sorted(line["description"] for line in own_lines) == ["New", "Shared"]


async def test_matched_line_response_includes_the_payment_name(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-15,Named,50.00,N1\n",
        closing="50.00",
    )
    assert imported.status_code == 200, imported.text
    line = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=1")).json()["items"][0]
    payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], bank_account=bank["id"], amount="50"
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    matched = await api_request(
        app,
        "POST",
        f"/api/v1/payments/statement-lines/{line['id']}/match",
        json={"payment_entry": payment["id"]},
    )
    assert matched.status_code == 200, matched.text
    context = (
        await api_request(app, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}")
    ).json()
    assert context["lines"][0]["payment_name"] == payment["name"]


async def test_base_currency_reconciliation_uses_the_statement_date(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    for amount, posting_date, payment_date in (
        ("50", "2026-02-10", "2026-02-15"),
        ("70", "2026-02-24", "2026-02-25"),
    ):
        invoice = await submitted_invoice(app, SALES, amount=amount, posting_date=posting_date)
        payment = await create_payment(
            app,
            payment_account=tenants["accounts"]["6700"],
            bank_account=bank["id"],
            amount=amount,
            posting_date=payment_date,
            allocations=[allocation(invoice, invoice_type="Sales Invoice", amount=amount)],
        )
        submitted = await submit_doc(app, PAYMENT, payment)
        assert submitted.status_code == 200, submitted.text
    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-15,Before,50.00,USD-1\n",
        statement_date="2026-02-20",
        closing="50",
    )
    assert imported.status_code == 200, imported.text
    context = (
        await api_request(app, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}")
    ).json()
    summary = context["summary"]
    assert summary["as_of"] == "2026-02-20"
    assert summary["currency_code"] == "USD"
    assert summary["places"] == 2
    assert summary["gl_balance"] == "50.00"
    assert summary["difference"] == "0.00"


async def test_imported_lines_use_the_bsl_naming_series(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    imported = await _import(app, bank["id"])
    assert imported.status_code == 200, imported.text
    lines = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")).json()["items"]
    assert lines
    assert all(re.fullmatch(r"BSL-\d{4}-\d{5}", line["name"]) for line in lines)


async def test_manual_duplicate_line_is_refused(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    imported = (await _import(app, bank["id"])).json()
    values = {
        "bank_account": bank["id"],
        "statement": imported["statement"]["id"],
        "line_date": "2026-02-18",
        "description": "Manual duplicate",
        "amount": "12.34",
        "currency_code": "USD",
    }
    first = await api_request(app, "POST", f"/api/v1/resource/{LINE}", json=values)
    assert first.status_code == 201, first.text
    second = await api_request(app, "POST", f"/api/v1/resource/{LINE}", json=values)
    assert second.status_code == 409, second.text
    assert "duplicate" in second.text.lower()


async def test_foreign_bank_balance_filters_currency_and_converts_base_only_entries(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_advance(app, accounts["6800"])
    bank = await create_bank_account(
        app, account=accounts["6700"], bank_name="KWD bank", currency="KWD"
    )
    invoice = await submitted_invoice(
        app,
        SALES,
        amount="50",
        posting_date="2026-02-10",
        currency="KWD",
        exchange_rate="2.48",
    )
    kdw_payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        bank_account=bank["id"],
        amount="50",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate="2.48",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="50")],
    )
    submitted = await submit_doc(app, PAYMENT, kdw_payment)
    assert submitted.status_code == 200, submitted.text

    jpy_payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="1000",
        currency="JPY",
        exchange_rate="0.0067",
        posting_date="2026-02-16",
    )
    submitted_jpy = await submit_doc(app, PAYMENT, jpy_payment)
    assert submitted_jpy.status_code == 200, submitted_jpy.text

    journal = await create_doc(
        app,
        "accounting.JournalEntry",
        {
            "posting_date": "2026-02-18",
            "remarks": "Base-only bank entry",
            "lines": [
                {"account": str(accounts["6700"]), "debit": "24.80", "credit": "0"},
                {"account": str(accounts["6100"]), "debit": "0", "credit": "24.80"},
            ],
        },
    )
    submitted_journal = await submit_doc(app, "accounting.JournalEntry", journal)
    assert submitted_journal.status_code == 200, submitted_journal.text

    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-15,KWD,50.00,K1\n",
        statement_date="2026-02-20",
        closing="60",
    )
    assert imported.status_code == 200, imported.text
    summary = (
        await api_request(app, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}")
    ).json()["summary"]
    assert summary["gl_balance"] == "60.000"
    assert summary["statement_closing_balance"] == "60.000"
    assert summary["difference"] == "0.000"


async def test_foreign_bank_without_a_quote_reports_unavailable(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(
        app, account=tenants["accounts"]["6700"], bank_name="KWD bank", currency="KWD"
    )
    imported = await _import(
        app,
        bank["id"],
        csv_text="Date,Description,Amount,Reference\n2026-02-01,Old,10.00,NOFX\n",
        statement_date="2026-02-01",
        closing="10",
    )
    assert imported.status_code == 200, imported.text
    summary = (
        await api_request(app, "GET", f"/api/v1/payments/reconciliation?bank_account={bank['id']}")
    ).json()["summary"]
    assert summary["gl_available"] is False
    assert summary["gl_balance"] is None
    assert summary["difference"] is None
    assert summary["unavailable_reason"] == "no exchange rate for the statement date"


async def test_statement_import_writes_its_lines_in_one_statement(
    payments_tenants: dict[str, Any],
) -> None:
    """A many-line file costs one line insert, not one per line (#356)."""
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    events: list[WriteEvent] = []

    async def record(event: WriteEvent) -> None:
        events.append(event)

    registration = write_hooks.register("payments.bank_statement_line", record, when="after")
    try:
        for account, count in (("6700", 3), ("6800", 60)):
            bank = await create_bank_account(
                app, account=tenants["accounts"][account], bank_name=f"Count Bank {account}"
            )
            rows = "".join(
                f"2026-02-{1 + index % 28:02d},Line {index},{index + 1}.00,R-{index}\n"
                for index in range(count)
            )
            events.clear()
            imported = await _import(
                app,
                bank["id"],
                csv_text="Date,Description,Amount,Reference\n" + rows,
                closing=str(sum(range(1, count + 1))),
            )
            assert imported.status_code == 200, imported.text
            assert imported.json()["line_count"] == count
            assert [(event.op, len(event.changes)) for event in events] == [("upsert", count)]
    finally:
        registration.remove()


PAYMENT_WORKFLOW = {
    "workflow": "Payment approval",
    "states": [{"name": "New", "docstatus": 0}, {"name": "Posted", "docstatus": 1}],
    "transitions": [{"name": "Post", "from": "New", "to": "Posted", "roles": ["Tenant Admin"]}],
}


async def test_a_payment_from_a_line_waits_for_its_approval_workflow(
    payments_tenants: dict[str, Any],
) -> None:
    """A draft, and the line stays open until the payment is approved (#410, #424)."""
    tenants = payments_tenants
    tenant_id = tenants["tenant_id"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    await _import(app, bank["id"])
    listed = await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")
    line = next(row for row in listed.json()["items"] if Decimal(row["amount"]) > 0)
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, 'payments.PaymentEntry', 'workflow', $2::jsonb)",
            tenant_id,
            json.dumps(PAYMENT_WORKFLOW),
        )
        path = f"/api/v1/payments/statement-lines/{line['id']}"
        made = await api_request(app, "POST", f"{path}/create-payment", json={"party": "ACME"})
        assert made.status_code == 200, made.text
        payment = made.json()["payment"]
        assert (payment["docstatus"], payment["workflow_state"]) == (0, "New")
        assert (made.json()["line"]["status"], made.json()["line"]["payment_entry"]) == (
            "Unmatched",
            None,
        )
        match = {"payment_entry": payment["id"]}
        early = await api_request(app, "POST", f"{path}/match", json=match)
        assert early.status_code == 400, early.text
        # A second click must not create a second payment for the line.
        again = await api_request(app, "POST", f"{path}/create-payment", json={"party": "ACME"})
        assert again.status_code == 409, again.text
        assert payment["name"] in again.json()["detail"]
        approved = await api_request(
            app,
            "POST",
            f"/api/v1/resource/payments.PaymentEntry/{payment['id']}/actions/Post",
            json={"version": payment["version"]},
        )
        assert approved.status_code == 200, approved.text
        # The approved payment is matched, not created again.
        again = await api_request(app, "POST", f"{path}/create-payment", json={"party": "ACME"})
        assert again.status_code == 409, again.text
        assert f"{payment['name']} was already created" in again.json()["detail"]
        # An identical line of the statement has a payment of its own.
        twin = await admin.fetchval(
            "INSERT INTO payments.bank_statement_line (tenant_id, name, bank_account, statement,"
            " line_date, description, amount, currency_code, reference, fingerprint)"
            " SELECT tenant_id, 'BSL-TWIN', bank_account, statement, line_date, description,"
            " amount, currency_code, reference, 'twin' FROM payments.bank_statement_line"
            " WHERE id = $1 RETURNING id",
            UUID(line["id"]),
        )
        twin_path = f"/api/v1/payments/statement-lines/{twin}"
        own = await api_request(app, "POST", f"{twin_path}/create-payment", json={"party": "ACME"})
        assert own.status_code == 200, own.text
        # Once another line took the payment, this one is free for a new one.
        taken = await api_request(app, "POST", f"{twin_path}/match", json=match)
        assert taken.json()["line"]["status"] == "Matched", taken.text
        free = await api_request(app, "POST", f"{path}/create-payment", json={"party": "ACME"})
        assert free.status_code == 200, free.text
        undone = await api_request(app, "POST", f"{twin_path}/unmatch")
        assert undone.status_code == 200, undone.text
        matched = await api_request(app, "POST", f"{path}/match", json=match)
        assert matched.json()["line"]["status"] == "Matched", matched.text
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await admin.close()


async def test_two_clicks_at_once_make_one_payment(payments_tenants: dict[str, Any]) -> None:
    """Under an approval workflow only the line's lock stands between them (#424)."""
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    await _import(app, bank["id"])
    listed = await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")
    line = next(row for row in listed.json()["items"] if Decimal(row["amount"]) > 0)
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, 'payments.PaymentEntry', 'workflow', $2::jsonb)",
            tenants["tenant_id"],
            json.dumps(PAYMENT_WORKFLOW),
        )
        async with admin.transaction():
            await admin.fetchrow(
                "SELECT id FROM payments.bank_statement_line WHERE id = $1 FOR NO KEY UPDATE",
                UUID(line["id"]),
            )
            clicks = [
                asyncio.create_task(
                    api_request(
                        app,
                        "POST",
                        f"/api/v1/payments/statement-lines/{line['id']}/create-payment",
                        json={"party": "ACME"},
                    )
                )
                for _ in range(2)
            ]
            done, _ = await asyncio.wait(clicks, timeout=1)
            assert not done, "both wait for the line"
        answers = await asyncio.wait_for(asyncio.gather(*clicks), timeout=30)
        assert sorted(answer.status_code for answer in answers) == [200, 409]
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", tenants["tenant_id"]
        )
        await admin.close()


async def test_an_amendment_still_belongs_to_its_statement_line(
    payments_tenants: dict[str, Any],
) -> None:
    """Else the line could be paid again beside the amendment (#424)."""
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    await _import(app, bank["id"])
    listed = await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")
    line = next(row for row in listed.json()["items"] if Decimal(row["amount"]) > 0)
    path = f"/api/v1/payments/statement-lines/{line['id']}"

    async def pay() -> Any:
        return await api_request(app, "POST", f"{path}/create-payment", json={"party": "ACME"})

    async def act(payment: dict[str, Any], action: str) -> Any:
        return await api_request(
            app,
            "POST",
            f"/api/v1/resource/payments.PaymentEntry/{payment['id']}/actions/{action}",
            json={"version": payment["version"]},
        )

    original = (await pay()).json()["payment"]
    assert (await api_request(app, "POST", f"{path}/unmatch")).status_code == 200
    cancelled = (await act(original, "cancel")).json()
    amended = await act(cancelled, "amend")
    assert amended.status_code == 200, amended.text
    assert amended.json()["statement_line"] == line["id"]
    # One payment for the line: no new one, and no second amendment.
    for second in (await pay(), await act(cancelled, "amend")):
        assert second.status_code == 409, second.text
        assert amended.json()["name"] in second.json()["detail"]
    submitted = await act(amended.json(), "submit")
    assert submitted.status_code == 200, submitted.text
    assert (await pay()).status_code == 409


async def test_matching_does_not_wait_for_a_foreign_key(payments_tenants: dict[str, Any]) -> None:
    """A row being written for the payment holds ``KEY SHARE`` on it: no reason to wait."""
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(app, account=tenants["accounts"]["6700"])
    await configure_advance(app, tenants["accounts"]["6800"])
    assert (await _import(app, bank["id"])).status_code == 200
    payment = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], bank_account=bank["id"], amount="50"
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    lines = (await api_request(app, "GET", f"/api/v1/resource/{LINE}?limit=100")).json()["items"]
    incoming = next(line for line in lines if Decimal(line["amount"]) == Decimal("50.00"))
    other = await connect_admin()
    try:
        async with other.transaction():
            await other.fetch(
                "SELECT 1 FROM payments.payment_entry WHERE id = $1 FOR KEY SHARE", payment["id"]
            )
            matched = await asyncio.wait_for(
                api_request(
                    app,
                    "POST",
                    f"/api/v1/payments/statement-lines/{incoming['id']}/match",
                    json={"payment_entry": payment["id"]},
                ),
                timeout=5,
            )
        assert matched.status_code == 200, matched.text
    finally:
        await other.close()
