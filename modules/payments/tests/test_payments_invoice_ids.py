"""An allocation pays its invoice however the id is written (issue #501)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from erp_core.testing import ID_SPELLINGS
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    create_payment,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PAYMENT = "payments.PaymentEntry"


@pytest.mark.parametrize("spell", ID_SPELLINGS.values(), ids=ID_SPELLINGS)
async def test_an_invoice_is_paid_once(
    payments_tenants: dict[str, Any], spell: Callable[[str], str]
) -> None:
    app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    account = payments_tenants["accounts"]["6700"]
    invoice = await submitted_invoice(app, SALES, amount="100")

    def part(amount: str) -> dict[str, Any]:
        row = allocation(invoice, invoice_type="Sales Invoice", amount=amount)
        return {**row, "invoice": spell(invoice["id"])}

    paid = await create_payment(app, amount="60", payment_account=account, allocations=[part("60")])
    submitted = await submit_doc(app, PAYMENT, paid)
    assert submitted.status_code == 200, submitted.text

    read = await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")
    assert Decimal(read.json()["outstanding_amount"]) == 40
    for amount, parts, status in (
        ("50", [part("50")], 400),
        ("40", [part("20"), allocation(invoice, invoice_type="Sales Invoice", amount="20")], 409),
    ):
        refused = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{PAYMENT}",
            json={
                "payment_type": "Receive",
                "party": "ACME",
                "posting_date": "2026-02-15",
                "payment_account": str(account),
                "amount": amount,
                "currency_code": "USD",
                "allocations": parts,
            },
        )
        assert refused.status_code == status, refused.text
    assert paid["allocations"][0]["invoice"] == invoice["id"]
