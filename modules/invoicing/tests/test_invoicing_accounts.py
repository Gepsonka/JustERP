"""Missing posting accounts are refused with a clear error (issue #60).

Only the receivable case had a test; a missing income, tax payable,
payable, expense or tax receivable account must also be a 400 naming
the role/setting before anything posts. Each case runs on a fresh
tenant and removes the matching leaves, then asserts no GL row exists
for the refused invoice.
"""

from __future__ import annotations

from typing import Any

import pytest
from invoicing_helpers import app_for, connect_admin, seed_invoice, submit_doc

pytestmark = pytest.mark.db

SALES_INVOICE = "invoicing.SalesInvoice"
PURCHASE_INVOICE = "invoicing.PurchaseInvoice"


async def _delete_accounts(tenant_id: Any, where: str, *params: Any) -> None:
    admin = await connect_admin()
    try:
        await admin.execute(
            "DELETE FROM accounting.account WHERE tenant_id = $1 AND " + where,
            tenant_id,
            *params,
        )
    finally:
        await admin.close()


async def _assert_no_posting(tenant_id: Any, invoice_id: str) -> None:
    admin = await connect_admin()
    try:
        count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
            tenant_id,
            invoice_id,
        )
        assert count == 0
    finally:
        await admin.close()


@pytest.mark.parametrize(
    ("invoice", "where", "params", "message"),
    [
        (SALES_INVOICE, "root_type = 'Income'", (), "income"),
        (SALES_INVOICE, "root_type = 'Liability' AND account_type = 'tax'", (), "tax"),
        (PURCHASE_INVOICE, "account_type = 'payable'", (), "payable"),
        (PURCHASE_INVOICE, "root_type = 'Expense'", (), "expense"),
        (
            PURCHASE_INVOICE,
            "root_type = 'Asset' AND account_type = 'tax'",
            (),
            "tax",
        ),
    ],
)
async def test_missing_account_refuses_the_submit(
    invoicing_tenants: dict[str, Any],
    invoice: str,
    where: str,
    params: tuple[Any, ...],
    message: str,
) -> None:
    tenants = invoicing_tenants
    app = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    await _delete_accounts(tenants["tenant_id"], where, *params)
    created = await seed_invoice(
        app,
        invoice,
        lines=[{"item": "Widget", "qty": "1", "rate": "100"}],
        tax_rate="10",
    )
    response = await submit_doc(app, invoice, created)
    assert response.status_code == 400, response.text
    assert message in response.text.lower()
    await _assert_no_posting(tenants["tenant_id"], created["id"])
