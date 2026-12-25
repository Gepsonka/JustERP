"""A posted invoice keeps the rate it was posted with, whatever the bank corrects.

The invoice stores its rate, and its ledger rows store it again; both are
frozen by the kernel's document rules. This proves that a correction arriving
through this module does not reach them.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import asyncpg
import pytest
from rates_helpers import MODULES, Office, open_office

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
CHART = (
    ("6000", "Accounts Receivable", "Asset", "receivable"),
    ("6100", "Sales Income", "Income", "none"),
)


async def _invoice(office: Office) -> dict[str, Any]:
    """A draft of 100 euros dated Tuesday."""
    return await office.create(
        INVOICE,
        customer="ACME",
        posting_date="2026-12-22",
        currency_code="EUR",
        lines=[{"item": "Work", "qty": "1", "rate": "100", "tax_rate": "0"}],
    )


async def _ledger(office: Office, invoice: dict[str, Any]) -> list[asyncpg.Record]:
    return list(
        await office.admin.fetch(
            "SELECT debit, credit, exchange_rate FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_id = $2 ORDER BY id",
            office.tenant_id,
            uuid.UUID(invoice["id"]),
        )
    )


async def test_a_correction_leaves_posted_invoices_alone() -> None:
    async with open_office(modules=(*MODULES, "accounting", "invoicing")) as office:
        for code, name, root_type, account_type in CHART:
            await office.create(
                "accounting.Account",
                account_code=code,
                account_name=name,
                root_type=root_type,
                account_type=account_type,
            )
        settings = await office.request("GET", "settings/invoicing.InvoiceSettings")
        response = await office.request(
            "PATCH",
            "settings/invoicing.InvoiceSettings",
            json={"version": settings.json()["version"], "base_currency": "HUF"},
        )
        assert response.status_code == 200, response.text
        await office.turn_on(await office.company(currency="HUF"))
        await office.schedule("2026-12-22T12:20")

        posted = await _invoice(office)
        # Found through the ordinary lookup: invoicing knows nothing of this module.
        assert Decimal(str(posted["exchange_rate"])) == Decimal("365.55")
        response = await office.request(
            "POST",
            f"resource/{INVOICE}/{posted['id']}/actions/submit",
            json={"version": posted["version"]},
        )
        assert response.status_code == 200, response.text
        before = await _ledger(office, posted)
        assert {row["exchange_rate"] for row in before} == {Decimal("365.55")}

        office.bank.correct("www.mnb.hu", "365,55", "365,95")
        await office.schedule("2026-12-23T12:20")

        assert (await office.rates("EUR", "HUF"))[date(2026, 12, 22)][0] == Decimal("365.95")
        assert await _ledger(office, posted) == before
        response = await office.request("GET", f"resource/{INVOICE}/{posted['id']}")
        assert Decimal(str(response.json()["exchange_rate"])) == Decimal("365.55")
        # A document written afterwards uses the corrected rate.
        assert Decimal(str((await _invoice(office))["exchange_rate"])) == Decimal("365.95")
