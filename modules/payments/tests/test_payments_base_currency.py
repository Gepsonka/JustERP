"""Payments and the base currency (issue #443).

A payment posting fixes the base currency. An invoice booked in another
one, by a tenant that changed it before that was refused, is not settled:
its receivable would be cleared with amounts in a different currency. A
draft payment's rate holds only against the base currency it was stated
against.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.data import Table, upsert
from erp_core.registries import build_engine_registries
from payments_helpers import (
    admin_dsn,
    allocation,
    api_request,
    app_for,
    cancel_doc,
    change_base_behind_the_guard,
    configure_advance,
    connect_admin,
    create_payment,
    fetch_gl,
    patch_doc,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PAYMENT = "payments.PaymentEntry"
SETTINGS = "/api/v1/settings/invoicing.InvoiceSettings"
OTHER_BASE = "payments.error.invoice_other_base"
TABLE = Table(
    "invoicing.invoice_settings",
    columns=("name", "base_currency", "modified_at", "version"),
    register=False,
)


def _admin_app(tenants: dict[str, Any]) -> Any:
    return app_for(tenants["users"]["admin"], ("Tenant Admin",))


async def _set_base(app: Any, code: str) -> Any:
    current = await api_request(app, "GET", SETTINGS)
    assert current.status_code == 200, current.text
    return await api_request(
        app,
        "PATCH",
        SETTINGS,
        json={"version": current.json()["version"], "base_currency": code},
    )


async def _advance(app: Any, tenants: dict[str, Any], **values: Any) -> dict[str, Any]:
    await configure_advance(app, tenants["accounts"]["6800"])
    return await create_payment(app, payment_account=tenants["accounts"]["6700"], **values)


@pytest.fixture(autouse=True)
async def registered_modules() -> None:
    """The write guards, as the API registers them; direct writes need them."""
    await build_engine_registries()


async def test_a_payment_fixes_the_base_currency(payments_tenants: dict[str, Any]) -> None:
    app = _admin_app(payments_tenants)
    assert (await _set_base(app, "EUR")).status_code == 200
    payment = await _advance(app, payments_tenants, currency="EUR")
    assert (await submit_doc(app, PAYMENT, payment)).status_code == 200

    response = await _set_base(app, "USD")
    assert response.status_code == 400, response.text
    assert response.json()["errors"][0]["code"] == "invoicing.error.base_currency_fixed"


@pytest.mark.parametrize(
    ("language", "message"),
    [
        (
            "en",
            (
                "{invoice} was booked while the base currency was USD, and it is EUR now, so it"
                " cannot be settled. Cancel the invoice and enter it again, so that it is booked"
                " in EUR."
            ),
        ),
        (
            "hu",
            (
                "A(z) {invoice} számlát USD alappénznemben könyvelték, a jelenlegi alappénznem"
                " viszont EUR, ezért nem egyenlíthető ki. Sztornózza a számlát, és rögzítse újra,"
                " hogy EUR alappénznemben legyen könyvelve."
            ),
        ),
    ],
)
async def test_an_invoice_booked_in_another_base_is_not_settled(
    payments_tenants: dict[str, Any], language: str, message: str
) -> None:
    tenants = payments_tenants
    tenant_id = tenants["tenant_id"]
    accounts = tenants["accounts"]
    app = _admin_app(tenants)
    invoice = await submitted_invoice(app, SALES, amount="20")
    await change_base_behind_the_guard(tenant_id, "EUR")
    payment = await create_payment(
        app,
        amount="20",
        currency="USD",
        exchange_rate="1.1",
        payment_account=accounts["6700"],
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="20")],
    )

    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/submit",
        json={"version": payment["version"]},
        headers={"Accept-Language": language},
    )

    assert response.status_code == 400, response.text
    body = response.json()
    assert body["errors"][0]["code"] == OTHER_BASE
    assert body["detail"] == message.format(invoice=invoice["name"])
    assert body["errors"][0]["field"] == "allocations[0].invoice"
    admin = await connect_admin()
    try:
        assert not await fetch_gl(admin, tenant_id, PAYMENT, UUID(payment["id"]))
    finally:
        await admin.close()


async def test_register_payment_is_refused_and_entering_it_again_makes_it_payable(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = _admin_app(tenants)
    invoice = await submitted_invoice(app, SALES, amount="20")
    await change_base_behind_the_guard(tenants["tenant_id"], "EUR")

    async def register(invoice_id: str) -> Any:
        return await api_request(
            app,
            "POST",
            f"/api/v1/payments/invoices/{SALES}/{invoice_id}/register-payment",
            json={
                "amount": "20",
                "posting_date": "2026-02-15",
                "payment_account": str(accounts["6700"]),
                "exchange_rate": "0.9",
            },
        )

    refused = await register(invoice["id"])
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == OTHER_BASE

    # What the message says to do.
    cancelled = await cancel_doc(app, SALES, invoice)
    assert cancelled.status_code == 200, cancelled.text
    again = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}",
        json={
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "currency_code": "USD",
            "exchange_rate": "0.9",
            "lines": [{"item": "Service", "qty": "1", "rate": "20"}],
        },
    )
    assert again.status_code == 201, again.text
    booked = await submit_doc(app, SALES, again.json())
    assert booked.status_code == 200, booked.text
    paid = await register(booked.json()["id"])
    assert paid.status_code == 200, paid.text
    assert paid.json()["invoice"]["status"] == "Paid"


# ---------------------------------------------------------------------------
# Draft rates
# ---------------------------------------------------------------------------
async def test_a_draft_rate_against_the_old_base_is_not_used(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = _admin_app(tenants)
    draft = await _advance(app, tenants, currency="GBP", exchange_rate="1.25")
    assert draft["base_currency"] == "USD"
    assert (await _set_base(app, "EUR")).status_code == 200

    refused = await submit_doc(app, PAYMENT, draft)
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "payments.error.rate_other_base"
    assert refused.json()["detail"] == (
        "The exchange rate 1.25 was entered while the base currency was USD, and it is EUR now."
        " Save the document to clear it, then enter the GBP to EUR rate."
    )

    # What the message says to do. A form sends every field, so an unchanged
    # rate is no new statement; entered again it is, though the same number.
    form = {"reference": "wire", "exchange_rate": "1.25"}
    cleared = await patch_doc(app, PAYMENT, draft, form)
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["exchange_rate"], cleared.json()["base_currency"]) == (None, "EUR")
    refused = await submit_doc(app, PAYMENT, cleared.json())
    assert refused.status_code == 400, refused.text
    assert "no exchange rate for GBP to EUR" in refused.json()["detail"]
    restated = await patch_doc(app, PAYMENT, cleared.json(), form)
    assert restated.status_code == 200, restated.text
    submitted = await submit_doc(app, PAYMENT, restated.json())
    assert submitted.status_code == 200, submitted.text
    assert Decimal(submitted.json()["exchange_rate"]) == Decimal("1.25")
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(draft["id"]))
        assert sum(Decimal(str(entry["debit"])) for entry in entries) == Decimal("125.00")
    finally:
        await admin.close()


async def test_a_payment_submitted_during_a_change_posts_in_the_new_currency(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = _admin_app(tenants)
    draft = await _advance(app, tenants, currency="EUR", exchange_rate="1.1")
    # The settings row exists before the change starts.
    assert (await api_request(app, "GET", SETTINGS)).status_code == 200

    change = await asyncpg.connect(admin_dsn())
    try:
        async with change.transaction():
            await upsert(
                change,
                TABLE,
                {"name": "invoicing.InvoiceSettings", "base_currency": "EUR"},
                conflict=["tenant_id"],
                update=["base_currency"],
                tenant_id=tenants["tenant_id"],
            )
            task = asyncio.create_task(submit_doc(app, PAYMENT, draft))
            done, _ = await asyncio.wait({task}, timeout=1.5)
            assert not done
        response = await task
    finally:
        await change.close()

    assert response.status_code == 200, response.text
    assert response.json()["base_currency"] == "EUR"
    assert Decimal(response.json()["exchange_rate"]) == 1
