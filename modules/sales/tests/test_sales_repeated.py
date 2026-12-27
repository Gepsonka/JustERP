"""An order or a delivery note that is asked for again is made once (issue #421)."""

from __future__ import annotations

from typing import Any

import pytest
from erp_core.testing import check_repeated_post
from sales_helpers import ADMIN_DSN, api_request, app_for
from test_sales_delivery import (
    DELIVERY,
    MAKE_DELIVERY,
    ORDER,
    QUOTATION,
    _create,
    _order_for,
    _seed_customer,
    _seed_item,
    _seed_warehouse,
)
from test_sales_flow import MAKE_ORDER

pytestmark = pytest.mark.db


async def test_one_order_from_a_quotation(sales_tenants: dict[str, Any]) -> None:
    member = sales_tenants["users"]["admin"]
    app = app_for(member, ("Tenant Admin",))
    customer, item = await _seed_customer(app), await _seed_item(app, "REPEAT-1")
    lines = [{"item": item["id"], "qty": "2", "rate": "10"}]
    quotation = await _create(
        app,
        QUOTATION,
        {"customer": customer["id"], "valid_until": "2027-06-30", "lines": lines},
    )
    for status in ("Sent", "Accepted"):
        changed = await api_request(
            app,
            "PATCH",
            f"/api/v1/resource/{QUOTATION}/{quotation['id']}",
            json={"version": quotation["version"], "status": status},
        )
        assert changed.status_code == 200, changed.text
        quotation = changed.json()

    path = MAKE_ORDER.format(id=quotation["id"])
    await check_repeated_post(app, path, {}, dsn=ADMIN_DSN, member=member, entities=[ORDER])


async def test_one_delivery_note_from_an_order(sales_tenants: dict[str, Any]) -> None:
    member = sales_tenants["users"]["admin"]
    app = app_for(member, ("Tenant Admin",))
    customer, item = await _seed_customer(app), await _seed_item(app, "REPEAT-2")
    warehouse = await _seed_warehouse(app, "Repeat")
    order = await _order_for(app, customer["id"], item["id"], "2")

    path, content = MAKE_DELIVERY.format(id=order["id"]), {"warehouse": warehouse["id"]}
    await check_repeated_post(app, path, content, dsn=ADMIN_DSN, member=member, entities=[DELIVERY])
