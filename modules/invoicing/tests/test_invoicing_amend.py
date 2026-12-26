"""Amending a foreign-currency invoice keeps its currency and rate (issue #436).

An amendment sends no fields: it copies the cancelled original. The
"fill in the base currency" default must not replace what was copied, and
the rate stays stated against the original's base currency, which is
server-managed and therefore not part of the copy.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    change_base_behind_the_guard,
    connect_admin,
    fetch_gl,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
SETTINGS = "/api/v1/settings/invoicing.InvoiceSettings"
LINES = [{"item": "Widget", "qty": "2", "rate": "50"}]


async def _set_base(app: Any, code: str) -> None:
    read = await api_request(app, "GET", SETTINGS)
    patched = await api_request(
        app,
        "PATCH",
        SETTINGS,
        json={"version": read.json()["version"], "base_currency": code},
    )
    assert patched.status_code == 200, patched.text


async def _cancelled(app: Any, entity: str, rate: str) -> dict[str, Any]:
    """A EUR invoice at ``rate``, submitted and cancelled."""
    invoice = await seed_invoice(app, entity, currency_code="EUR", exchange_rate=rate, lines=LINES)
    submitted = await submit_doc(app, entity, invoice)
    assert submitted.status_code == 200, submitted.text
    cancelled = await cancel_doc(app, entity, submitted.json())
    assert cancelled.status_code == 200, cancelled.text
    return cancelled.json()


async def _amend(app: Any, entity: str, doc: dict[str, Any]) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{doc['id']}/actions/amend",
        json={"version": doc["version"]},
    )


@pytest.mark.parametrize(
    ("entity", "base", "rate"),
    [
        (SALES, "USD", "1.2"),
        (PURCHASE, "USD", "1.2"),
        # A base other than the column default: the copy does not carry it.
        (SALES, "HUF", "390.5"),
        (PURCHASE, "HUF", "390.5"),
    ],
)
async def test_amendment_keeps_currency_and_rate(
    invoicing_tenants: dict[str, Any], entity: str, base: str, rate: str
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    await _set_base(app, base)
    original = await _cancelled(app, entity, rate)

    response = await _amend(app, entity, original)

    assert response.status_code == 200, response.text
    amended = response.json()
    assert amended["currency_code"] == "EUR"
    assert amended["base_currency"] == base
    assert Decimal(amended["exchange_rate"]) == Decimal(rate)
    assert Decimal(amended["grand_total"]) == Decimal(100)
    submitted = await submit_doc(app, entity, amended)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, invoicing_tenants["tenant_id"], entity, amended["id"])
    finally:
        await admin.close()
    party_leg = next(entry for entry in entries if entry["party_type"] is not None)
    assert party_leg["transaction_currency"] == "EUR"
    assert party_leg["debit"] + party_leg["credit"] == Decimal(100) * Decimal(rate)


@pytest.mark.parametrize("entity", [SALES, PURCHASE])
async def test_amendment_drops_a_rate_stated_against_another_base(
    invoicing_tenants: dict[str, Any], entity: str
) -> None:
    """390.5 is forints per euro: in a dollar ledger it is not a rate at all.

    A tenant can have changed its base before that was refused (#443). Without
    a Currency Rate to replace the old rate the amendment is refused rather
    than drafted with it.
    """
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    await _set_base(app, "HUF")
    original = await _cancelled(app, entity, "390.5")
    await change_base_behind_the_guard(invoicing_tenants["tenant_id"], "USD")

    response = await _amend(app, entity, original)

    assert response.status_code == 400, response.text
    codes = [problem.get("code") for problem in response.json()["errors"]]
    assert codes == ["invoicing.error.missing_exchange_rate"]
