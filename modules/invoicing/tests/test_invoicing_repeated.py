"""An invoice that is asked for again is made once (issue #421)."""

from __future__ import annotations

from typing import Any

import pytest
from erp_core.testing import check_repeated_post
from invoicing_helpers import admin_dsn, app_for
from test_invoicing_line_ids import PURCHASE_ROLES
from test_invoicing_overbilling import (
    PURCHASE_INVOICE,
    SALES_INVOICE,
    _delivery,
    _purchase_masters,
    _purchase_order,
    _receipt,
    _sales_masters,
    _sales_order,
)

pytestmark = pytest.mark.db


@pytest.mark.parametrize("source", ["sales.SalesOrder", "sales.DeliveryNote"])
async def test_one_sales_invoice(sales_tenant: dict[str, Any], source: str) -> None:
    member = sales_tenant["users"]["admin"]
    app = app_for(member, ("Tenant Admin",))
    masters = await _sales_masters(app)
    document = await _sales_order(app, masters, qty="10")
    route = "sales-orders"
    if source == "sales.DeliveryNote":
        document, route = await _delivery(app, masters, document), "delivery-notes"
    await check_repeated_post(
        app,
        f"/api/v1/invoicing/{route}/{document['id']}/make-invoice",
        {},
        dsn=admin_dsn(),
        member=member,
        entities=(SALES_INVOICE, source),
    )


@pytest.mark.parametrize("source", ["purchasing.PurchaseOrder", "purchasing.PurchaseReceipt"])
async def test_one_purchase_invoice(purchasing_tenant: dict[str, Any], source: str) -> None:
    member = purchasing_tenant["users"]["admin"]
    app = app_for(member, PURCHASE_ROLES)
    masters = await _purchase_masters(app)
    document = await _purchase_order(app, masters, qty="10")
    route = "purchase-orders"
    if source == "purchasing.PurchaseReceipt":
        document, route = await _receipt(app, masters, document), "purchase-receipts"
    await check_repeated_post(
        app,
        f"/api/v1/invoicing/{route}/{document['id']}/make-invoice",
        {},
        dsn=admin_dsn(),
        member=member,
        entities=(PURCHASE_INVOICE, source),
    )
