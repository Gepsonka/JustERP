"""Printed payment receipts show what is stored (issue #526).

The page comes from the printing API. Without printing, payments ships nothing
and works as before.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from decimal import Decimal
from html import unescape
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from erp_core.data import TenantConnection
from erp_core.modules.features import invalidate_feature_cache
from erp_core.registries import build_engine_registries
from erp_core.services import ServiceRegistry, get_service_registry, set_service_registry
from erp_core.testing import clear_module_enabled_cache
from erp_payments import module as payments_module
from erp_payments.fixtures import ensure_default_formats
from payments_helpers import (
    allocation,
    api_request,
    app_for,
    cancel_doc,
    configure_advance,
    connect_admin,
    create_payment,
    submit_doc,
    submitted_invoice,
)

pytestmark = pytest.mark.db

FORMATS = "/api/v1/m/printing/formats"
SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
PAYMENT = "payments.PaymentEntry"


@pytest_asyncio.fixture
async def printing_tenant(payments_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The money tenant with printing, and payments enabled after it."""
    tenant_id = payments_tenants["tenant_id"]
    before = get_service_registry()
    await build_engine_registries()
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'printing', 'enabled')",
            tenant_id,
        )
        invalidate_feature_cache(str(tenant_id))
        clear_module_enabled_cache()
        context: Any = SimpleNamespace(
            connection=TenantConnection(admin, tenant_id), tenant_id=tenant_id
        )
        # Twice: the second time there is nothing left to add.
        await payments_module.on_install(context)
        await payments_module.on_upgrade(context, "0.0.1")
        yield payments_tenants
    finally:
        set_service_registry(before)
        await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
        await admin.close()


async def _page(app: Any, document_id: str, entity: str = PAYMENT) -> tuple[str, dict[str, Any]]:
    """The printed page of a document, and the document as it is stored."""
    listed = await api_request(app, "GET", FORMATS, params={"entity": entity})
    [shipped] = listed.json()
    response = await api_request(
        app,
        "POST",
        f"{FORMATS}/{shipped['id']}/preview",
        json={"entity": entity, "document_id": document_id},
    )
    assert response.status_code == 200, response.text
    stored = await api_request(app, "GET", f"/api/v1/resource/{entity}/{document_id}")
    page: str = response.json()["html"]
    return page[page.index("<body") :], stored.json()


def _rows(page: str) -> dict[str, str]:
    """The first and the last cell of every table row."""
    rows = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.DOTALL):
        cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, flags=re.DOTALL)
        rows[unescape(cells[0]).strip()] = unescape(cells[-1]).strip()
    return rows


def _number(text: str) -> Decimal:
    return Decimal(re.sub(r"[^\d.]", "", text))


async def test_a_receipt_prints_its_stored_amounts(printing_tenant: dict[str, Any]) -> None:
    """Two invoices, one of them paid in part, and a rest nobody has used yet."""
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    accounts = printing_tenant["accounts"]
    await configure_advance(app, accounts["6800"])
    first = await submitted_invoice(app, SALES, amount="1234.56")
    second = await submitted_invoice(app, SALES, amount="1000")
    payment = await create_payment(
        app,
        amount="1500",
        payment_account=accounts["6700"],
        reference="TRX-77",
        allocations=[
            allocation(first, invoice_type="Sales Invoice", amount="1234.56"),
            allocation(second, invoice_type="Sales Invoice", amount="100.01"),
        ],
    )
    page, _stored = await _page(app, payment["id"])
    assert ">DRAFT<" in page
    # Only the submit works it out; until then a zero would be wrong.
    assert "Not used for an invoice" not in page

    assert (await submit_doc(app, PAYMENT, payment)).status_code == 200
    page, stored = await _page(app, payment["id"])
    rows = _rows(page)
    assert "DRAFT" not in page
    assert "Payment receipt" in page
    assert "Received from" in page
    assert "ACME" in page
    assert rows["Reference"] == "TRX-77"
    assert _number(rows["Amount"]) == Decimal(stored["amount"]) == 1500
    assert _number(rows["Not used for an invoice"]) == Decimal(stored["unallocated_amount"])
    assert Decimal(stored["unallocated_amount"]) == Decimal("165.43")
    for item in stored["allocations"]:
        assert _number(rows[item["invoice_name"]]) == Decimal(item["allocated_amount"])

    assert (await cancel_doc(app, PAYMENT, stored)).status_code == 200
    page, _stored = await _page(app, payment["id"])
    assert ">CANCELLED<" in page
    assert "This document has been cancelled" in page


async def test_a_payment_to_a_supplier_in_a_foreign_currency(
    printing_tenant: dict[str, Any],
) -> None:
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    invoice = await submitted_invoice(
        app, PURCHASE, amount="250.50", currency_code="EUR", exchange_rate="1.0835"
    )
    payment = await create_payment(
        app,
        payment_type="Pay",
        amount="250.50",
        currency="EUR",
        exchange_rate="1.0835",
        payment_account=printing_tenant["accounts"]["6700"],
        allocations=[allocation(invoice, invoice_type="Purchase Invoice", amount="250.50")],
    )
    assert (await submit_doc(app, PAYMENT, payment)).status_code == 200
    page, stored = await _page(app, payment["id"])
    rows = _rows(page)
    assert "Payment voucher" in page
    assert "Paid to" in page
    assert rows["Exchange rate"] == f"1 EUR = 1.0835 {stored['base_currency']}"
    assert rows["Amount"] == "€250.50"
    assert rows[invoice["name"]] == "€250.50"
    assert "Not used for an invoice" not in page


async def test_without_printing_there_are_no_formats(payments_tenants: dict[str, Any]) -> None:
    """The package is absent from the build: nobody provides the service."""
    before = get_service_registry()
    empty = ServiceRegistry()
    empty.freeze()
    set_service_registry(empty)
    db = await connect_admin()
    try:
        context: Any = SimpleNamespace(connection=db, tenant_id=payments_tenants["tenant_id"])
        await payments_module.on_install(context)
        await payments_module.on_upgrade(context, "0.0.1")
        assert await ensure_default_formats(db, tenant_id=context.tenant_id) == []
    finally:
        set_service_registry(before)
        await db.close()
