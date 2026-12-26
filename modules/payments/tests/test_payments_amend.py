"""An amended payment's rate holds only against its original's base currency (#436).

The submit writes `base_currency` beside the rate. When the tenant's base
currency has changed since, the amendment drops the copied rate, so its
submit quotes one again or refuses.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.hooks import HookRegistry
from payments_helpers import (
    api_request,
    app_for,
    change_base_behind_the_guard,
    configure_advance,
    connect_admin,
    create_payment,
    fetch_gl,
    submit_doc,
)

pytestmark = pytest.mark.db

PAYMENT = "payments.PaymentEntry"
SETTINGS = "/api/v1/settings/invoicing.InvoiceSettings"


async def _set_base(app: Any, code: str) -> None:
    read = await api_request(app, "GET", SETTINGS)
    patched = await api_request(
        app,
        "PATCH",
        SETTINGS,
        json={"version": read.json()["version"], "base_currency": code},
    )
    assert patched.status_code == 200, patched.text


async def _cancelled(
    app: Any, accounts: dict[str, UUID], *, currency: str, rate: str
) -> dict[str, Any]:
    """An advance payment at ``rate``, submitted and cancelled."""
    await configure_advance(app, accounts["6800"])
    payment = await create_payment(
        app, payment_account=accounts["6700"], currency=currency, exchange_rate=rate
    )
    submitted = await submit_doc(app, PAYMENT, payment)
    assert submitted.status_code == 200, submitted.text
    cancelled = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/cancel",
        json={"version": submitted.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    return cancelled.json()


async def _amend(app: Any, doc: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{doc['id']}/actions/amend",
        json={"version": doc["version"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _posted_base_amount(tenant_id: UUID, payment: dict[str, Any]) -> Decimal:
    admin = await connect_admin()
    try:
        entries = await fetch_gl(admin, tenant_id, PAYMENT, UUID(payment["id"]))
    finally:
        await admin.close()
    return sum((Decimal(str(entry["debit"])) for entry in entries), Decimal(0))


async def test_amended_payment_keeps_its_rate(
    payments_tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    await _set_base(app, "HUF")
    original = await _cancelled(app, payments_tenants["accounts"], currency="EUR", rate="391")
    seen: list[tuple[frozenset[str], str]] = []
    dispatch = HookRegistry.dispatch

    async def spy(
        self: HookRegistry, entity: str, event: Any, doc: Any, ctx: Any, **options: Any
    ) -> None:
        if (entity, event) == (PAYMENT, "before_insert"):
            seen.append((ctx.provided_fields, ctx.amended_from["name"]))
        await dispatch(self, entity, event, doc, ctx, **options)

    monkeypatch.setattr(HookRegistry, "dispatch", spy)

    amended = await _amend(app, original)

    assert Decimal(amended["exchange_rate"]) == Decimal(391)
    [(provided, source)] = seen
    assert source == original["name"]
    assert {"party", "amount", "currency_code", "exchange_rate"} <= provided
    # No rows were copied, so a hook may still default them.
    assert "allocations" not in provided
    submitted = await submit_doc(app, PAYMENT, amended)
    assert submitted.status_code == 200, submitted.text
    posted = await _posted_base_amount(payments_tenants["tenant_id"], amended)
    assert posted == Decimal(39100)


async def test_amendment_after_a_base_change_needs_a_new_rate(
    payments_tenants: dict[str, Any],
) -> None:
    """391 is forints per euro: posted in a dollar ledger it is a wrong amount."""
    app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    await _set_base(app, "HUF")
    original = await _cancelled(app, payments_tenants["accounts"], currency="EUR", rate="391")
    await change_base_behind_the_guard(payments_tenants["tenant_id"], "USD")

    amended = await _amend(app, original)

    assert amended["exchange_rate"] is None
    refused = await submit_doc(app, PAYMENT, amended)
    assert refused.status_code == 400, refused.text
    assert [problem["field"] for problem in refused.json()["errors"]] == ["exchange_rate"]


async def test_amendment_after_a_base_change_takes_the_quote(
    fx_tenant: dict[str, Any],
) -> None:
    app = app_for(fx_tenant["users"]["admin"], ("Tenant Admin",))
    await _set_base(app, "JPY")
    original = await _cancelled(app, fx_tenant["accounts"], currency="KWD", rate="450")
    await change_base_behind_the_guard(fx_tenant["tenant_id"], "USD")

    amended = await _amend(app, original)
    submitted = await submit_doc(app, PAYMENT, amended)

    assert submitted.status_code == 200, submitted.text
    assert Decimal(submitted.json()["exchange_rate"]) == Decimal("2.48")
    posted = await _posted_base_amount(fx_tenant["tenant_id"], amended)
    assert posted == Decimal(248)
