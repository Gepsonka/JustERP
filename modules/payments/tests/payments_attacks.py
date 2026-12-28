"""Attacks on the payments routes and documents (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from accounting_attacks import chart
from invoicing_attacks import SALES_INVOICE, sales_invoice
from isolation_kit import Attack, Call, Company, Prepared, Submittable

API = "/api/v1/payments"
PAYMENT = "payments.PaymentEntry"
_HEADER = "date,description,amount,reference"
_MAPPING = {name: name for name in _HEADER.split(",")}


async def bank_account(c: Company) -> str:
    """A bank master of its own, so its latest statement is the test's."""
    accounts = await c.once(chart)
    bank = await c.create(
        "payments.BankAccount",
        {
            "bank_name": c.unique("bank-"),
            "account": accounts["bank"],
            "currency_code": "USD",
            "active": True,
        },
    )
    return str(bank["id"])


def _statement_csv(c: Company) -> dict[str, Any]:
    return {
        "statement_date": "2026-03-20",
        "closing_balance": "100",
        "csv_text": f"{_HEADER}\n2026-03-15,{c.unique('in-')},100,{c.unique('ref-')}\n",
        "mapping": _MAPPING,
    }


async def statement(c: Company) -> dict[str, str]:
    """An imported statement with one incoming line of 100."""
    bank = await bank_account(c)
    imported = await c.ok(
        "POST", f"{API}/statements/import", json={"bank_account": bank, **_statement_csv(c)}
    )
    shown = await c.ok("GET", f"{API}/reconciliation", params={"bank_account": bank})
    return {
        "bank_account": bank,
        "statement": str(imported["statement"]["id"]),
        "line": str(shown["lines"][0]["id"]),
    }


async def advance_account(c: Company) -> None:
    """Where the part of a payment that pays no invoice goes."""
    accounts = await c.once(chart)
    url = "/api/v1/settings/payments.PaymentSettings"
    settings = await c.ok("GET", url)
    await c.ok(
        "PATCH",
        url,
        json={"version": settings["version"], "advance_account": accounts["clearing"]},
    )


async def submitted_sales_invoice(c: Company) -> dict[str, Any]:
    return await c.act(SALES_INVOICE, await sales_invoice(c), "submit")


async def payment(c: Company, bank: str | None = None) -> dict[str, Any]:
    """A draft receipt of 100 that pays a posted invoice."""
    accounts = await c.once(chart)
    invoice = await submitted_sales_invoice(c)
    return await c.create(
        PAYMENT,
        {
            "payment_type": "Receive",
            "party": invoice["customer"],
            "posting_date": "2026-03-15",
            "payment_account": accounts["bank"],
            "amount": "100",
            "currency_code": "USD",
            "bank_account": bank,
            "allocations": [
                {
                    "invoice_type": "Sales Invoice",
                    "invoice": invoice["id"],
                    "invoice_name": invoice["name"],
                    "allocated_amount": "100",
                }
            ],
        },
    )


async def _register(c: Company) -> Prepared:
    accounts = await c.once(chart)
    invoice = await submitted_sales_invoice(c)
    return Prepared(
        ids={
            "invoice": invoice["id"],
            "payment_account": accounts["bank"],
            "bank_account": await bank_account(c),
        },
        call=lambda i: Call(
            path={"invoice_entity": SALES_INVOICE, "invoice_id": i["invoice"]},
            json={
                "amount": "100",
                "posting_date": "2026-03-15",
                "payment_account": i["payment_account"],
                "bank_account": i["bank_account"],
            },
        ),
    )


async def _reconciliation(c: Company) -> Prepared:
    made = await statement(c)
    return Prepared(
        ids={"bank_account": made["bank_account"], "statement": made["statement"]},
        call=lambda i: Call(query={"bank_account": i["bank_account"], "statement": i["statement"]}),
    )


async def _import(c: Company) -> Prepared:
    csv = _statement_csv(c)
    return Prepared(
        ids={"bank_account": await bank_account(c)},
        call=lambda i: Call(json={"bank_account": i["bank_account"], **csv}),
    )


async def _replace(c: Company) -> Prepared:
    """Another file that takes the place of a statement."""
    made = await statement(c)
    csv = _statement_csv(c)
    return Prepared(
        ids={"bank_account": made["bank_account"], "replaces": made["statement"]},
        call=lambda i: Call(
            json={"bank_account": i["bank_account"], "replaces": i["replaces"], **csv}
        ),
    )


async def _create_payment(c: Company) -> Prepared:
    await c.once(advance_account)
    made = await statement(c)
    party = c.unique("party-")
    return Prepared(
        ids={"line": made["line"]},
        call=lambda i: Call(path={"line_id": i["line"]}, json={"party": party}),
    )


async def _match(c: Company) -> Prepared:
    made = await statement(c)
    paid = await c.act(PAYMENT, await payment(c, made["bank_account"]), "submit")
    return Prepared(
        ids={"line": made["line"], "payment": paid["id"]},
        call=lambda i: Call(path={"line_id": i["line"]}, json={"payment_entry": i["payment"]}),
    )


async def _unmatch(c: Company) -> Prepared:
    made = await statement(c)
    paid = await c.act(PAYMENT, await payment(c, made["bank_account"]), "submit")
    await c.ok(
        "POST", f"{API}/statement-lines/{made['line']}/match", json={"payment_entry": paid["id"]}
    )
    return Prepared(ids={"line": made["line"]}, call=lambda i: Call(path={"line_id": i["line"]}))


ROUTES = [
    Attack(f"POST {API}/invoices/{{invoice_entity}}/{{invoice_id}}/register-payment", _register),
    Attack(f"GET {API}/reconciliation", _reconciliation),
    Attack(f"POST {API}/statements/import", _import, holds=()),
    Attack(f"POST {API}/statements/import", _replace, holds=()),
    Attack(f"POST {API}/statement-lines/{{line_id}}/create-payment", _create_payment),
    Attack(f"POST {API}/statement-lines/{{line_id}}/match", _match),
    Attack(f"POST {API}/statement-lines/{{line_id}}/unmatch", _unmatch),
]

DOCUMENTS = [Submittable(PAYMENT, payment)]
