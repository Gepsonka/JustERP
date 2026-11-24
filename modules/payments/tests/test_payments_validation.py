"""Payment input, account and abuse-path guards (issue #61)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    cancel_doc,
    configure_payment_settings,
    connect_admin,
    create_bank_account,
    create_payment,
    seed_invoice,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PAYMENT = "payments.PaymentEntry"
SETTINGS = "payments.PaymentSettings"


async def test_currency_places_are_checked_with_field_errors(
    payments_tenants: dict[str, Any], fx_tenant: dict[str, Any]
) -> None:
    del fx_tenant
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, SALES, amount="100")
    too_many_amount = await create_payment(
        app, payment_account=tenants["accounts"]["6700"], amount="99.995"
    )
    refused_amount = await submit_doc(app, PAYMENT, too_many_amount)
    assert refused_amount.status_code == 400, refused_amount.text
    assert any(error["field"] == "amount" for error in refused_amount.json()["errors"])

    too_many_allocation = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="100.00",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="99.995")],
    )
    refused_allocation = await submit_doc(app, PAYMENT, too_many_allocation)
    assert refused_allocation.status_code == 400, refused_allocation.text
    assert any(
        error["field"] == "allocations[0].allocated_amount"
        for error in refused_allocation.json()["errors"]
    )


@pytest.mark.parametrize(
    ("currency", "amount", "good", "bad"),
    [("JPY", "1000", "1000", "1000.5"), ("KWD", "1.234", "1.234", "1.2345")],
)
async def test_foreign_currency_places(
    fx_tenant: dict[str, Any], currency: str, amount: str, good: str, bad: str
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        SALES,
        posting_date="2026-02-15",
        currency=currency,
        lines=[{"item": "Service", "qty": "1", "rate": amount, "tax_rate": "0"}],
        exchange_rate="1",
    )
    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount=bad,
        currency=currency,
        posting_date="2026-02-15",
        exchange_rate="1",
        allocations=[allocation(submitted.json(), invoice_type="Sales Invoice", amount=good)],
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "amount" for error in refused.json()["errors"])


@pytest.mark.parametrize(
    ("currency", "amount"),
    [("USD", "0.01"), ("JPY", "1"), ("KWD", "0.005")],
)
async def test_near_zero_full_payment_reaches_paid(
    fx_tenant: dict[str, Any], currency: str, amount: str
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        SALES,
        posting_date="2026-02-15",
        currency=currency,
        lines=[{"item": "Service", "qty": "1", "rate": amount, "tax_rate": "0"}],
        exchange_rate="1",
    )
    submitted_invoice_doc = await submit_doc(app, SALES, invoice)
    assert submitted_invoice_doc.status_code == 200, submitted_invoice_doc.text
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount=amount,
        currency=currency,
        posting_date="2026-02-15",
        exchange_rate="1",
        allocations=[
            allocation(submitted_invoice_doc.json(), invoice_type="Sales Invoice", amount=amount)
        ],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
    assert Decimal(reread["outstanding_amount"]) == Decimal(0)
    assert reread["status"] == "Paid"


async def test_payment_and_advance_accounts_are_restricted(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6000"],
        amount="10",
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "payment_account" for error in refused.json()["errors"])

    read = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    settings = read.json()
    bad_advance = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={
            "version": settings["version"],
            "advance_account": str(tenants["accounts"]["6100"]),
        },
    )
    assert bad_advance.status_code == 400, bad_advance.text
    assert any(error["field"] == "advance_account" for error in bad_advance.json()["errors"])


async def test_inactive_bank_account_is_refused_on_submit(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(
        app, account=tenants["accounts"]["6700"], bank_name="Inactive", active=False
    )
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="10",
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert "inactive" in refused.text.lower()


async def test_double_submit_cancel_twice_and_partial_invoice_cancel(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, SALES, amount="100")
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="40",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="40")],
    )
    first = await submit_doc(app, PAYMENT, payment)
    assert first.status_code == 200, first.text
    again = await submit_doc(app, PAYMENT, first.json())
    assert again.status_code == 400, again.text
    cancelled = await cancel_doc(app, PAYMENT, first.json())
    assert cancelled.status_code == 200, cancelled.text
    cancelled_again = await cancel_doc(app, PAYMENT, cancelled.json())
    assert cancelled_again.status_code == 400, cancelled_again.text

    partial = await submitted_invoice(app, SALES, amount="100")
    partial_payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="40",
        allocations=[allocation(partial, invoice_type="Sales Invoice", amount="40")],
    )
    submitted = await submit_doc(app, PAYMENT, partial_payment)
    assert submitted.status_code == 200, submitted.text
    invoice_read = (
        await api_request(app, "GET", f"/api/v1/resource/{SALES}/{partial['id']}")
    ).json()
    assert invoice_read["status"] == "Partially Paid"
    refused = await cancel_doc(app, SALES, invoice_read)
    assert refused.status_code == 400, refused.text


async def test_register_payment_abuse_paths(payments_tenants: dict[str, Any]) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(tenants["other"], ("Tenant Admin",))
    cancelled_invoice = await submitted_invoice(app, SALES, amount="10")
    cancelled = await cancel_doc(app, SALES, cancelled_invoice)
    assert cancelled.status_code == 200, cancelled.text
    refused_cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/payments/invoices/{SALES}/{cancelled_invoice['id']}/register-payment",
        json={
            "amount": "10",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
        },
    )
    assert refused_cancelled.status_code == 400, refused_cancelled.text

    foreign = await submitted_invoice(theirs, SALES, amount="10")
    refused_foreign = await api_request(
        app,
        "POST",
        f"/api/v1/payments/invoices/{SALES}/{foreign['id']}/register-payment",
        json={
            "amount": "10",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
        },
    )
    assert refused_foreign.status_code == 404, refused_foreign.text

    invoice = await submitted_invoice(app, SALES, amount="10")
    refused_account = await api_request(
        app,
        "POST",
        f"/api/v1/payments/invoices/{SALES}/{invoice['id']}/register-payment",
        json={
            "amount": "10",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["other_accounts"]["6700"]),
        },
    )
    assert refused_account.status_code == 400, refused_account.text


async def test_register_payment_without_reference_and_with_overpay_advance(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(
        app, advance=tenants["accounts"]["6800"], exchange=tenants["accounts"]["6801"]
    )
    invoice = await submitted_invoice(app, SALES, amount="100")
    response = await api_request(
        app,
        "POST",
        f"/api/v1/payments/invoices/{SALES}/{invoice['id']}/register-payment",
        json={
            "amount": "100",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["payment"]["reference"] is None

    second = await submitted_invoice(app, SALES, amount="50")
    overpay = await api_request(
        app,
        "POST",
        f"/api/v1/payments/invoices/{SALES}/{second['id']}/register-payment",
        json={
            "amount": "60",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
        },
    )
    assert overpay.status_code == 200, overpay.text
    assert Decimal(overpay.json()["payment"]["unallocated_amount"]) == Decimal("10")
    assert Decimal(overpay.json()["invoice"]["outstanding_amount"]) == Decimal(0)


async def test_submit_rechecks_the_invoice_currency(
    payments_tenants: dict[str, Any],
) -> None:
    from payments_helpers import allocation, connect_admin

    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, SALES, amount="10")
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="10",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="10")],
    )
    admin = await connect_admin()
    try:
        async with admin.transaction():
            await admin.execute("SET LOCAL session_replication_role = 'replica'")
            await admin.execute(
                "UPDATE invoicing.sales_invoice SET currency_code = 'EUR' WHERE id = $1",
                UUID(invoice["id"]),
            )
    finally:
        await admin.close()
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert "currency" in refused.text.lower()


async def test_bank_account_currency_must_match_the_payment(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(
        app, account=tenants["accounts"]["6700"], bank_name="EUR bank", currency="EUR"
    )
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        bank_account=bank["id"],
        amount="10",
        currency="USD",
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert "currency" in refused.text.lower()


async def test_exchange_gain_loss_account_must_be_a_profit_and_loss_leaf(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    read = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    settings = read.json()
    refused = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={
            "version": settings["version"],
            "exchange_gain_loss_account": str(tenants["accounts"]["6700"]),
        },
    )
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "exchange_gain_loss_account" for error in refused.json()["errors"])


async def test_service_revalidates_advance_and_exchange_account_types(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    settings = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    assert settings.status_code == 200, settings.text
    payment = await create_payment(
        app, payment_account=accounts["6700"], amount="10", currency="USD"
    )
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE payments.payment_settings SET advance_account = $1 WHERE tenant_id = $2",
            accounts["6100"],
            tenants["tenant_id"],
        )
    finally:
        await admin.close()
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "advance_account" for error in refused.json()["errors"])
    assert "wrong root type" in refused.text

    bank = await create_bank_account(app, account=accounts["6700"], bank_name="KWD", currency="KWD")
    invoice = await seed_invoice(
        app,
        SALES,
        posting_date="2026-02-15",
        currency="KWD",
        lines=[{"item": "Service", "qty": "1", "rate": "100", "tax_rate": "0"}],
        exchange_rate="2.48",
    )
    submitted_invoice = await submit_doc(app, SALES, invoice)
    assert submitted_invoice.status_code == 200, submitted_invoice.text
    fx_payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        bank_account=bank["id"],
        amount="100",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate="2.60",
        allocations=[
            allocation(submitted_invoice.json(), invoice_type="Sales Invoice", amount="100")
        ],
    )
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE payments.payment_settings"
            " SET advance_account = $1, exchange_gain_loss_account = $2"
            " WHERE tenant_id = $3",
            accounts["6800"],
            accounts["6700"],
            tenants["tenant_id"],
        )
    finally:
        await admin.close()
    refused_fx = await submit_doc(app, PAYMENT, fx_payment)
    assert refused_fx.status_code == 400, refused_fx.text
    assert any(
        error["field"] == "exchange_gain_loss_account" for error in refused_fx.json()["errors"]
    )
    assert "wrong root type" in refused_fx.text


async def test_draft_write_refuses_wrong_invoice_type_and_submit_still_checks(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    sales_invoice = await submitted_invoice(app, SALES, amount="100")
    purchase_invoice = await submitted_invoice(app, "invoicing.PurchaseInvoice", amount="100")

    wrong_receive = await api_request(
        app,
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
                allocation(purchase_invoice, invoice_type="Purchase Invoice", amount="10")
            ],
        },
    )
    assert wrong_receive.status_code == 400, wrong_receive.text
    assert any(error["field"] == "allocations" for error in wrong_receive.json()["errors"])
    assert "Sales Invoice" in wrong_receive.text

    wrong_pay = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}",
        json={
            "payment_type": "Pay",
            "party": "ACME",
            "posting_date": "2026-02-15",
            "payment_account": str(tenants["accounts"]["6700"]),
            "amount": "100",
            "currency_code": "USD",
            "allocations": [allocation(sales_invoice, invoice_type="Sales Invoice", amount="10")],
        },
    )
    assert wrong_pay.status_code == 400, wrong_pay.text
    assert any(error["field"] == "allocations" for error in wrong_pay.json()["errors"])

    # Submit keeps its own check when a direct write bypasses the draft hook.
    draft = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="100",
        allocations=[allocation(sales_invoice, invoice_type="Sales Invoice", amount="10")],
    )
    admin = await connect_admin()
    try:
        async with admin.transaction():
            await admin.execute("SET LOCAL session_replication_role = 'replica'")
            await admin.execute(
                "UPDATE payments.payment_allocation SET invoice_type = 'Purchase Invoice'"
                " WHERE parent_id = $1",
                UUID(draft["id"]),
            )
    finally:
        await admin.close()
    refused = await submit_doc(app, PAYMENT, draft)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "allocations" for error in refused.json()["errors"])


async def test_amount_edit_and_submit_both_refuse_allocations_above_amount(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(app, SALES, amount="100")
    draft = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="100",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="80")],
    )
    patched = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{PAYMENT}/{draft['id']}",
        json={"version": draft["version"], "amount": "50"},
    )
    assert patched.status_code == 400, patched.text
    assert any(error["field"] == "allocations" for error in patched.json()["errors"])
    assert "exceed the payment amount" in patched.text

    draft_service = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="100",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="80")],
    )
    admin = await connect_admin()
    try:
        async with admin.transaction():
            await admin.execute("SET LOCAL session_replication_role = 'replica'")
            await admin.execute(
                "UPDATE payments.payment_entry SET amount = 50 WHERE id = $1",
                UUID(draft_service["id"]),
            )
    finally:
        await admin.close()
    refused = await submit_doc(app, PAYMENT, draft_service)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "allocations" for error in refused.json()["errors"])
    assert "exceed the payment amount" in refused.text


async def test_unknown_currency_is_refused_with_a_field_error(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    payment = await create_payment(
        app,
        payment_account=tenants["accounts"]["6700"],
        amount="10",
        currency="ZZZ",
        exchange_rate="1",
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "currency_code" for error in refused.json()["errors"])
    assert "unknown currency" in refused.text.lower()
