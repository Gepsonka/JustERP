"""Invoice input bounds and settings validation (issue #60 review).

Hostile quantities/rates must be a 400 naming the line, not a database
CHECK violation surfacing as a 500; the base currency must be an ISO
code (and an active currency with Master data); and a due date before
the posting date is refused at the API, matching the database CHECK.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
SETTINGS = "invoicing.InvoiceSettings"
THIS_YEAR = datetime.now(UTC).year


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


LINES = [{"item": "Widget", "qty": "1", "rate": "10"}]


@pytest.mark.parametrize(
    ("year", "status"),
    [(26, 400), (1989, 400), (1990, 201), (THIS_YEAR + 10, 201), (THIS_YEAR + 11, 400)],
)
async def test_a_posting_date_nobody_can_mean_is_refused(
    invoicing_tenants: dict[str, Any], year: int, status: int
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))

    response = await _create(app, LINES, posting_date=f"{year:04}-02-10")

    assert response.status_code == status, response.text
    if status == 400:
        assert response.json()["errors"][0]["field"] == "posting_date"
        assert response.json()["detail"] == (
            f"The posting date must be in a year from 1990 to {THIS_YEAR + 10}."
        )


async def _with_date(invoice: dict[str, Any], value: str) -> None:
    """The date as it could be stored before such dates were refused."""
    admin = await connect_admin()
    try:
        await admin.execute(
            f"UPDATE invoicing.sales_invoice SET posting_date = '{value}' WHERE id = $1",  # noqa: S608
            UUID(invoice["id"]),
        )
    finally:
        await admin.close()


async def test_a_draft_with_an_old_mistyped_date_can_be_corrected(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    draft = (await _create(app, LINES)).json()
    await _with_date(draft, "9995-01-01")

    other_field = await patch_doc(
        app, INVOICE, draft, {"remarks": "x", "posting_date": "9995-01-01"}
    )
    assert other_field.status_code == 200, other_field.text
    refused = await submit_doc(app, INVOICE, other_field.json())
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["field"] == "posting_date"
    corrected = await patch_doc(app, INVOICE, other_field.json(), {"posting_date": "2026-01-01"})
    assert corrected.status_code == 200, corrected.text
    assert (await submit_doc(app, INVOICE, corrected.json())).status_code == 200


async def test_an_invoice_with_a_mistyped_date_can_be_amended(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Tenant Admin",))
    issued = (await submit_doc(app, INVOICE, (await _create(app, LINES)).json())).json()
    cancelled = (await cancel_doc(app, INVOICE, issued)).json()
    await _with_date(issued, "9995-01-01")

    amended = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{INVOICE}/{issued['id']}/actions/amend",
        json={"version": cancelled["version"]},
    )

    assert amended.status_code == 200, amended.text
    assert amended.json()["posting_date"] == "9995-01-01"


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
