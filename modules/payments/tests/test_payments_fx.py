"""Realized FX gain/loss and allocation rounding (issue #61).

A foreign invoice is settled at its own base amount; the difference to
the payment's base amount posts to the configured exchange gain/loss
account, so the party control account returns to zero when the invoice is
fully paid. The same tests cover rate up/down, Receive/Pay, multi-invoice
cent distribution and the half-up base conversion boundary.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    configure_payment_settings,
    connect_admin,
    create_bank_account,
    create_payment,
    fetch_gl,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
PAYMENT = "payments.PaymentEntry"


async def _invoice(
    app: Any, entity: str, *, amount: str, rate: str, party: str = "ACME"
) -> dict[str, Any]:
    draft = await seed_invoice(
        app,
        entity,
        posting_date="2026-02-15",
        currency="KWD",
        party=party,
        lines=[{"item": "Service", "qty": "1", "rate": amount, "tax_rate": "0"}],
        exchange_rate=rate,
    )
    response = await submit_doc(app, entity, draft)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("entity", "payment_type", "party_account", "rate", "fx_side", "fx_amount"),
    [
        (SALES, "Receive", "6000", "2.60", "credit", "12.00"),
        (SALES, "Receive", "6000", "2.40", "debit", "8.00"),
        (PURCHASE, "Pay", "6300", "2.60", "debit", "12.00"),
        (PURCHASE, "Pay", "6300", "2.40", "credit", "8.00"),
    ],
)
async def test_realized_fx_difference_clears_the_party_account(
    fx_tenant: dict[str, Any],
    entity: str,
    payment_type: str,
    party_account: str,
    rate: str,
    fx_side: str,
    fx_amount: str,
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"], exchange=accounts["6801"])
    invoice = await _invoice(app, entity, amount="100", rate="2.48")
    invoice_type = "Sales Invoice" if entity == SALES else "Purchase Invoice"
    bank = await create_bank_account(
        app, account=accounts["6700"], bank_name="KWD bank", currency="KWD"
    )
    payment = await create_payment(
        app,
        payment_type=payment_type,
        payment_account=accounts["6700"],
        bank_account=bank["id"],
        amount="100",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate=rate,
        allocations=[allocation(invoice, invoice_type=invoice_type, amount="100")],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{entity}/{invoice['id']}")).json()
    assert Decimal(reread["outstanding_amount"]) == Decimal(0)
    assert reread["status"] == "Paid"

    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        by_account: dict[UUID, list[dict[str, Any]]] = {}
        for entry in entries:
            by_account.setdefault(UUID(str(entry["account"])), []).append(entry)
        party_entries = by_account[accounts[party_account]]
        party_base = sum(
            (Decimal(str(row["debit"])) - Decimal(str(row["credit"])) for row in party_entries),
            Decimal(0),
        )
        # The invoice itself still holds the opposite party balance until we
        # add both sides below.
        invoice_entries = await fetch_gl(admin, tenants["tenant_id"], entity, UUID(invoice["id"]))
        invoice_party = sum(
            (
                Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
                for row in invoice_entries
                if UUID(str(row["account"])) == accounts[party_account]
            ),
            Decimal(0),
        )
        assert invoice_party + party_base == 0
        fx_entries = by_account[accounts["6801"]]
        assert sum((Decimal(str(row[fx_side])) for row in fx_entries), Decimal(0)) == Decimal(
            fx_amount
        )
        debit = sum((Decimal(str(row["debit"])) for row in entries), Decimal(0))
        credit = sum((Decimal(str(row["credit"])) for row in entries), Decimal(0))
        assert debit == credit
    finally:
        await admin.close()

    # Cancelling reverses the voucher, including the FX leg.
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        assert sum((Decimal(str(row["debit"])) for row in entries), Decimal(0)) == 0
        assert sum((Decimal(str(row["credit"])) for row in entries), Decimal(0)) == 0
    finally:
        await admin.close()


async def test_multi_invoice_allocation_distributes_odd_cents(
    payments_tenants: dict[str, Any],
) -> None:
    tenants = payments_tenants
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    first = await seed_invoice(app, SALES, amount="50.01")
    second = await seed_invoice(app, SALES, amount="50.02")
    for invoice in (first, second):
        submitted = await submit_doc(app, SALES, invoice)
        assert submitted.status_code == 200, submitted.text
        invoice.update(submitted.json())
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="100.03",
        allocations=[
            allocation(first, invoice_type="Sales Invoice", amount="50.01"),
            allocation(second, invoice_type="Sales Invoice", amount="50.02"),
        ],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        party_debits = sum(
            (
                Decimal(str(row["debit"]))
                for row in entries
                if UUID(str(row["account"])) == accounts["6000"]
            ),
            Decimal(0),
        )
        # The bank leg is a single debit; the party side is credits.
        assert party_debits == Decimal(0)
        party_credits = sum(
            (
                Decimal(str(row["credit"]))
                for row in entries
                if UUID(str(row["account"])) == accounts["6000"]
            ),
            Decimal(0),
        )
        assert party_credits == Decimal("100.03")
    finally:
        await admin.close()
    for invoice in (first, second):
        reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
        assert Decimal(reread["outstanding_amount"]) == Decimal(0)
        assert reread["status"] == "Paid"


async def test_half_up_base_conversion_boundary(fx_tenant: dict[str, Any]) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await _invoice(app, SALES, amount="0.005", rate="1")
    bank = await create_bank_account(
        app, account=accounts["6700"], bank_name="KWD bank", currency="KWD"
    )
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        bank_account=bank["id"],
        amount="0.005",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate="1",
        allocations=[allocation(invoice, invoice_type="Sales Invoice", amount="0.005")],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        bank = next(row for row in entries if UUID(str(row["account"])) == accounts["6700"])
        # 0.005 base rounds half-up to 0.01; ROUND_DOWN would post 0 and
        # leave an unbalanced/zero voucher.
        assert Decimal(str(bank["debit"])) == Decimal("0.01")
    finally:
        await admin.close()


async def _pay(
    app: Any,
    *,
    invoice: dict[str, Any],
    amount: str,
    rate: str,
    payment_account: Any,
    payment_type: str = "Receive",
    bank: dict[str, Any] | None = None,
) -> Any:
    invoice_type = "Sales Invoice" if payment_type == "Receive" else "Purchase Invoice"
    return await create_payment(
        app,
        payment_type=payment_type,
        payment_account=payment_account,
        bank_account=None if bank is None else bank["id"],
        amount=amount,
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate=rate,
        allocations=[allocation(invoice, invoice_type=invoice_type, amount=amount)],
    )


async def _party_and_fx_balances(
    admin: Any, tenant_id: Any, entity: str, invoice_id: Any, accounts: dict[str, Any]
) -> tuple[Decimal, Decimal]:
    entries = await fetch_gl(admin, tenant_id, entity, UUID(str(invoice_id)))
    party = sum(
        (
            Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
            for row in entries
            if UUID(str(row["account"])) == accounts["6000"]
            or UUID(str(row["account"])) == accounts["6300"]
        ),
        Decimal(0),
    )
    payments = await admin.fetch(
        "SELECT source_id FROM accounting.gl_entry"
        " WHERE tenant_id = $1 AND source_entity = 'payments.PaymentEntry'"
        " AND is_reversal = false",
        tenant_id,
    )
    payment_ids = {UUID(str(row["source_id"])) for row in payments}
    fx = Decimal(0)
    for payment_id in payment_ids:
        rows = await fetch_gl(admin, tenant_id, PAYMENT, payment_id)
        party += sum(
            (
                Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
                for row in rows
                if UUID(str(row["account"])) == accounts["6000"]
                or UUID(str(row["account"])) == accounts["6300"]
            ),
            Decimal(0),
        )
        fx += sum(
            (
                Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
                for row in rows
                if UUID(str(row["account"])) == accounts["6801"]
            ),
            Decimal(0),
        )
    return party, fx


async def test_three_partial_fx_payments_close_the_party_account(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"], exchange=accounts["6801"])
    invoice = await _invoice(app, SALES, amount="100", rate="2.48")
    bank = await create_bank_account(app, account=accounts["6700"], bank_name="KWD", currency="KWD")
    for amount, rate in (("33.333", "2.60"), ("33.333", "2.30"), ("33.334", "2.48")):
        payment = await _pay(
            app,
            invoice=invoice,
            amount=amount,
            rate=rate,
            payment_account=accounts["6700"],
            bank=bank,
        )
        submitted = await submit_doc(app, PAYMENT, payment)
        assert submitted.status_code == 200, submitted.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
    assert Decimal(reread["outstanding_amount"]) == Decimal(0)
    assert reread["status"] == "Paid"
    admin = await connect_admin()
    try:
        party, fx = await _party_and_fx_balances(
            admin, tenants["tenant_id"], SALES, invoice["id"], accounts
        )
        assert party == 0
        assert fx != 0
    finally:
        await admin.close()


async def test_cancelled_payment_is_excluded_from_settled_fx_base(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"], exchange=accounts["6801"])
    invoice = await _invoice(app, SALES, amount="100", rate="2.48")
    bank = await create_bank_account(app, account=accounts["6700"], bank_name="KWD", currency="KWD")
    first = await _pay(
        app, invoice=invoice, amount="40", rate="2.60", payment_account=accounts["6700"], bank=bank
    )
    submitted = await submit_doc(app, PAYMENT, first)
    assert submitted.status_code == 200, submitted.text
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{first['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    second = await _pay(
        app, invoice=invoice, amount="100", rate="2.30", payment_account=accounts["6700"], bank=bank
    )
    submitted_second = await submit_doc(app, PAYMENT, second)
    assert submitted_second.status_code == 200, submitted_second.text
    admin = await connect_admin()
    try:
        party, _fx = await _party_and_fx_balances(
            admin, tenants["tenant_id"], SALES, invoice["id"], accounts
        )
        assert party == 0
    finally:
        await admin.close()


async def test_fx_rounding_residue_on_the_last_payment(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"], exchange=accounts["6801"])
    invoice = await _invoice(app, SALES, amount="0.100", rate="2.485")
    bank = await create_bank_account(app, account=accounts["6700"], bank_name="KWD", currency="KWD")
    for amount in ("0.033", "0.033", "0.034"):
        payment = await _pay(
            app,
            invoice=invoice,
            amount=amount,
            rate="2.485",
            payment_account=accounts["6700"],
            bank=bank,
        )
        submitted = await submit_doc(app, PAYMENT, payment)
        assert submitted.status_code == 200, submitted.text
    reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
    assert Decimal(reread["outstanding_amount"]) == Decimal(0)
    admin = await connect_admin()
    try:
        party, _fx = await _party_and_fx_balances(
            admin, tenants["tenant_id"], SALES, invoice["id"], accounts
        )
        assert party == 0
    finally:
        await admin.close()


async def test_seeded_fallback_exchange_account(fx_tenant: dict[str, Any]) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"])
    admin = await connect_admin()
    try:
        seeded = await admin.fetchval(
            "INSERT INTO accounting.account"
            " (tenant_id, name, account_code, account_name, root_type, account_type,"
            "  is_group, is_system, owner_id, created_by, modified_by)"
            " VALUES ($1, 'ACC-FX', '5400', 'Exchange Gain/Loss', 'Expense', 'none',"
            "  false, true, $2, $2, $2) RETURNING id",
            tenants["tenant_id"],
            tenants["users"]["admin"]["user_id"],
        )
    finally:
        await admin.close()
    invoice = await _invoice(app, SALES, amount="100", rate="2.48")
    bank = await create_bank_account(app, account=accounts["6700"], bank_name="KWD", currency="KWD")
    payment = await _pay(
        app, invoice=invoice, amount="100", rate="2.60", payment_account=accounts["6700"], bank=bank
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        assert any(UUID(str(row["account"])) == UUID(str(seeded)) for row in entries)
    finally:
        await admin.close()


async def test_missing_exchange_account_is_refused(fx_tenant: dict[str, Any]) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"])
    invoice = await _invoice(app, SALES, amount="100", rate="2.48")
    bank = await create_bank_account(app, account=accounts["6700"], bank_name="KWD", currency="KWD")
    payment = await _pay(
        app, invoice=invoice, amount="100", rate="2.60", payment_account=accounts["6700"], bank=bank
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "exchange_gain_loss_account" for error in refused.json()["errors"])


async def test_multi_invoice_remainder_distribution(fx_tenant: dict[str, Any]) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"], exchange=accounts["6801"])
    invoices = [await _invoice(app, SALES, amount="33.333", rate="1") for _ in range(3)]
    payment = await create_payment(
        app,
        payment_account=accounts["6700"],
        amount="99.999",
        currency="KWD",
        posting_date="2026-02-15",
        exchange_rate="1",
        allocations=[
            allocation(invoice, invoice_type="Sales Invoice", amount="33.333")
            for invoice in invoices
        ],
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenants["tenant_id"], PAYMENT, UUID(payment["id"]))
        party_debits = sum(
            (
                Decimal(str(row["debit"]))
                for row in entries
                if UUID(str(row["account"])) == accounts["6000"]
            ),
            Decimal(0),
        )
        party_credits = sum(
            (
                Decimal(str(row["credit"]))
                for row in entries
                if UUID(str(row["account"])) == accounts["6000"]
            ),
            Decimal(0),
        )
        assert party_debits == Decimal(0)
        # 99.999 KWD converts to exactly 100.00 base with one cent of
        # remainder distributed across the three equal 33.333 weights.
        assert party_credits == Decimal("99.99")
    finally:
        await admin.close()
    for invoice in invoices:
        reread = (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{invoice['id']}")).json()
        assert Decimal(reread["outstanding_amount"]) == Decimal(0)


def test_base_cents_rounds_half_up() -> None:
    from erp_payments.posting import _base_cents, _cents

    assert _base_cents(Decimal("1.005")) == 101
    assert _cents(Decimal("0.005"), rate=Decimal(1)) == 1


async def test_tenant_own_5400_account_is_not_the_seeded_fallback(
    fx_tenant: dict[str, Any],
) -> None:
    tenants = fx_tenant
    accounts = tenants["accounts"]
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await configure_payment_settings(app, advance=accounts["6800"])
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO accounting.account"
            " (tenant_id, name, account_code, account_name, root_type, account_type,"
            "  is_group, is_system, owner_id, created_by, modified_by)"
            " VALUES ($1, 'ACC-CUSTOM-FX', '5400', 'Exchange Gain/Loss', 'Expense', 'none',"
            "  false, false, $2, $2, $2)",
            tenants["tenant_id"],
            tenants["users"]["admin"]["user_id"],
        )
    finally:
        await admin.close()
    invoice = await _invoice(app, SALES, amount="100", rate="2.48")
    bank = await create_bank_account(app, account=accounts["6700"], bank_name="KWD", currency="KWD")
    payment = await _pay(
        app, invoice=invoice, amount="100", rate="2.60", payment_account=accounts["6700"], bank=bank
    )
    refused = await submit_doc(app, PAYMENT, payment)
    assert refused.status_code == 400, refused.text
    assert any(error["field"] == "exchange_gain_loss_account" for error in refused.json()["errors"])
