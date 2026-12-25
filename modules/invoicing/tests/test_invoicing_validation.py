"""Invoice input bounds and settings validation (issue #60 review).

Hostile quantities/rates must be a 400 naming the line, not a database
CHECK violation surfacing as a 500; the base currency must be an ISO
code (and an active currency with Master data); and a due date before
the posting date is refused at the API, matching the database CHECK.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    connect_admin,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
SETTINGS = "invoicing.InvoiceSettings"


async def _create(app: Any, lines: list[dict[str, Any]], **extra: Any) -> Any:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{INVOICE}",
        json={
            "customer": "ACME",
            "posting_date": "2026-02-10",
            **extra,
            "lines": lines,
        },
    )


@pytest.mark.parametrize(
    "lines",
    [
        [{"item": "Huge", "qty": "99999999999", "rate": "99999999999"}],
        [
            {
                "item": "Huge tax",
                "qty": "9999999999999999",
                "rate": "1",
                "tax_rate": "100",
            }
        ],
        [
            {"item": "A", "qty": "6000000000000000", "rate": "1"},
            {"item": "B", "qty": "6000000000000000", "rate": "1"},
        ],
    ],
)
async def test_oversized_amounts_are_a_400(
    invoicing_tenants: dict[str, Any], lines: list[dict[str, Any]]
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    response = await _create(app, lines)
    assert response.status_code == 400, response.text
    assert response.json()["type"] == "validation_error"
    listed = await api_request(app, "GET", f"/api/v1/resource/{INVOICE}?limit=10")
    assert listed.json()["items"] == []


@pytest.mark.parametrize("value", ["; drop table x;--", "A" * 200, "US", "US1"])
async def test_base_currency_shape_is_refused(
    invoicing_tenants: dict[str, Any], value: str
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    read = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    assert read.status_code == 200, read.text
    response = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": read.json()["version"], "base_currency": value},
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == "base_currency" for error in response.json()["errors"])


async def test_blank_base_currency_stores_no_explicit_choice(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    read = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    response = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": read.json()["version"], "base_currency": ""},
    )
    assert response.status_code == 200, response.text
    assert response.json()["base_currency"] == ""


async def test_base_currency_is_uppercased(invoicing_tenants: dict[str, Any]) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    read = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    response = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": read.json()["version"], "base_currency": "eur"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["base_currency"] == "EUR"


async def test_base_currency_needs_an_active_masterdata_currency(
    fx_tenant: dict[str, Any],
) -> None:
    tenant = fx_tenant
    app = app_for(tenant["users"]["admin"], ("Tenant Admin",))
    read = await api_request(app, "GET", f"/api/v1/settings/{SETTINGS}")
    assert read.status_code == 200, read.text
    unknown = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": read.json()["version"], "base_currency": "AAA"},
    )
    assert unknown.status_code == 400, unknown.text
    assert "AAA" in unknown.text
    # A known, active currency is accepted (JPY has no decimals).
    known = await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": read.json()["version"], "base_currency": "jpy"},
    )
    assert known.status_code == 200, known.text
    assert known.json()["base_currency"] == "JPY"


async def test_due_date_before_posting_date_is_refused(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    response = await _create(
        app,
        [{"item": "Widget", "qty": "1", "rate": "10"}],
        due_date="2026-02-01",
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == "due_date" for error in response.json()["errors"])


async def test_a_duplicate_submit_leaves_one_balanced_voucher(
    invoicing_tenants: dict[str, Any],
) -> None:
    """The lifecycle guard and the ledger hold under a stale-version retry."""
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(app, INVOICE, lines=[{"item": "Widget", "qty": "1", "rate": "10"}])
    first = await submit_doc(app, INVOICE, invoice)
    assert first.status_code == 200, first.text
    second = await submit_doc(app, INVOICE, invoice)
    # The version is compared before the docstatus (#404): the retry still
    # names the version the first submit moved on, a 409 like the lock race.
    assert second.status_code == 409, second.text
    assert second.json()["details"]["current_version"] == first.json()["version"]
    admin = await connect_admin()
    try:
        count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
            invoicing_tenants["tenant_id"],
            invoice["id"],
        )
        assert count == 2
    finally:
        await admin.close()
