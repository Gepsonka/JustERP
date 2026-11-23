"""Invoicing permissions (issue #60, ARCHITECTURE.md §15).

Tenant Admin and Invoicing Manager hold the full billing set; Invoicing
User reads, creates and submits but edits only owned drafts and cannot
cancel or delete; Visitor reads. Nobody edits a submitted invoice, and
the settings singleton stays manager-only to write. Grants are judged
by the engine on every generic path, so these are real API requests.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES_INVOICE = "invoicing.SalesInvoice"
PURCHASE_INVOICE = "invoicing.PurchaseInvoice"
INVOICES = (SALES_INVOICE, PURCHASE_INVOICE)


def _apps(tenants: dict[str, Any]) -> dict[str, Any]:
    users = tenants["users"]
    return {
        "admin": app_for(users["admin"], ("Tenant Admin",)),
        "clerk": app_for(users["clerk"], ("Invoicing User",)),
        "manager": app_for(users["manager"], ("Invoicing Manager", "Accounts Manager")),
        "visitor": app_for(users["visitor"], ("Visitor",)),
    }


@pytest.mark.parametrize("invoice", INVOICES)
async def test_invoicing_user_creates_and_edits_own_drafts_only(
    invoicing_tenants: dict[str, Any], invoice: str
) -> None:
    apps = _apps(invoicing_tenants)
    own = await seed_invoice(apps["clerk"], invoice, lines=[{"item": "A", "qty": "1", "rate": "5"}])
    patched = await patch_doc(apps["clerk"], invoice, own, {"remarks": "mine"})
    assert patched.status_code == 200, patched.text

    foreign = await seed_invoice(
        apps["admin"], invoice, lines=[{"item": "B", "qty": "1", "rate": "5"}]
    )
    refused = await patch_doc(apps["clerk"], invoice, foreign, {"remarks": "not mine"})
    assert refused.status_code == 403, refused.text
    managed = await patch_doc(apps["manager"], invoice, foreign, {"remarks": "manager"})
    assert managed.status_code == 200, managed.text

    deleted = await api_request(
        apps["clerk"],
        "DELETE",
        f"/api/v1/resource/{invoice}/{own['id']}",
        json={"version": patched.json()["version"]},
    )
    assert deleted.status_code == 403, deleted.text


@pytest.mark.parametrize("invoice", INVOICES)
async def test_submitted_invoices_freeze_and_cancel_is_manager_only(
    invoicing_tenants: dict[str, Any], invoice: str
) -> None:
    apps = _apps(invoicing_tenants)
    created = await seed_invoice(
        apps["clerk"], invoice, lines=[{"item": "A", "qty": "1", "rate": "5"}]
    )
    submitted = await submit_doc(apps["clerk"], invoice, created)
    assert submitted.status_code == 200, submitted.text
    submitted_doc = submitted.json()

    frozen = await patch_doc(apps["manager"], invoice, submitted_doc, {"remarks": "late"})
    assert frozen.status_code == 400, frozen.text
    denied = await cancel_doc(apps["clerk"], invoice, submitted_doc)
    assert denied.status_code == 403, denied.text
    cancelled = await cancel_doc(apps["manager"], invoice, submitted_doc)
    assert cancelled.status_code == 200, cancelled.text


@pytest.mark.parametrize("invoice", INVOICES)
async def test_visitor_has_no_invoice_access(
    invoicing_tenants: dict[str, Any], invoice: str
) -> None:
    """The matrix grants no invoicing right to Visitor: read and create are 403."""
    apps = _apps(invoicing_tenants)
    created = await seed_invoice(
        apps["admin"], invoice, lines=[{"item": "A", "qty": "1", "rate": "5"}]
    )
    read = await api_request(apps["visitor"], "GET", f"/api/v1/resource/{invoice}/{created['id']}")
    assert read.status_code == 403, read.text
    denied = await api_request(
        apps["visitor"],
        "POST",
        f"/api/v1/resource/{invoice}",
        json={
            "customer": "ACME",
            "supplier": "ACME",
            "posting_date": "2026-02-10",
            "lines": [{"item": "A", "qty": "1", "rate": "5"}],
        },
    )
    assert denied.status_code == 403, denied.text


async def test_invoice_settings_are_manager_only_to_write(
    invoicing_tenants: dict[str, Any],
) -> None:
    apps = _apps(invoicing_tenants)
    read = await api_request(apps["clerk"], "GET", "/api/v1/settings/invoicing.InvoiceSettings")
    assert read.status_code == 200, read.text
    settings = read.json()
    denied = await api_request(
        apps["clerk"],
        "PATCH",
        "/api/v1/settings/invoicing.InvoiceSettings",
        json={"version": settings["version"], "base_currency": "EUR"},
    )
    assert denied.status_code == 403, denied.text
    allowed = await api_request(
        apps["manager"],
        "PATCH",
        "/api/v1/settings/invoicing.InvoiceSettings",
        json={"version": settings["version"], "base_currency": "EUR"},
    )
    assert allowed.status_code == 200, allowed.text
    # The account links are writable by the manager.
    linked = await api_request(
        apps["manager"],
        "PATCH",
        "/api/v1/settings/invoicing.InvoiceSettings",
        json={
            "version": allowed.json()["version"],
            "income_account": str(invoicing_tenants["accounts"]["6100"]),
        },
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["income_account"] == str(invoicing_tenants["accounts"]["6100"])


async def test_ledger_rows_stay_read_only_for_everyone(
    invoicing_tenants: dict[str, Any],
) -> None:
    apps = _apps(invoicing_tenants)
    invoice = await seed_invoice(
        apps["admin"], SALES_INVOICE, lines=[{"item": "A", "qty": "1", "rate": "5"}]
    )
    submitted = await submit_doc(apps["admin"], SALES_INVOICE, invoice)
    assert submitted.status_code == 200, submitted.text
    response = await api_request(
        apps["admin"], "GET", "/api/v1/resource/accounting.GLEntry?limit=5"
    )
    assert response.status_code == 200, response.text
    assert response.json()["items"]
    entry_id = response.json()["items"][0]["id"]
    written = await api_request(
        apps["admin"],
        "POST",
        "/api/v1/resource/accounting.GLEntry",
        json={
            "account": str(invoicing_tenants["accounts"]["6000"]),
            "posting_date": "2026-02-10",
            "debit": "10",
            "credit": "0",
        },
    )
    assert written.status_code == 403, written.text
    patched = await api_request(
        apps["admin"],
        "PATCH",
        f"/api/v1/resource/accounting.GLEntry/{entry_id}",
        json={"version": 1, "remarks": "edited"},
    )
    assert patched.status_code == 403, patched.text
