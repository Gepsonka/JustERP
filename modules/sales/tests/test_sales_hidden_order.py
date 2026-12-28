"""A delivery note never tells whether an order exists that the person may not read (#529)."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from sales_helpers import ADMIN_DSN, app_for
from test_sales_delivery import ORDER, _order_for
from test_sales_line_ids import _another_order, _change, _create, _note
from test_sales_simultaneous import _order

pytestmark = pytest.mark.db

SELLER = ("Sales User", "Stock User")


async def _only_own_orders(tenant_id: Any) -> None:
    """Sellers read the orders they made, and no others."""
    rule = {
        "entity": ORDER,
        "roles": list(SELLER),
        "filter": {"field": "owner_id", "op": "=", "value": "$user.id"},
    }
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'record_rule', $3::jsonb)",
            tenant_id,
            ORDER,
            json.dumps(rule),
        )
    finally:
        await admin.close()
    invalidate_all_cached()


async def test_hidden_foreign_and_unknown_orders_are_refused_alike(
    sales_tenants: dict[str, Any],
) -> None:
    owner = app_for(sales_tenants["users"]["admin"], ("Tenant Admin",))
    hidden, warehouse = await _order(owner)
    foreign = await _another_order(app_for(sales_tenants["other"], ("Tenant Admin",)))
    await _only_own_orders(sales_tenants["tenant_id"])
    seller = app_for(sales_tenants["users"]["seller"], SELLER)
    own = await _order_for(seller, hidden["customer"], hidden["lines"][0]["item"], "10")
    draft = await _create(seller, _note(own, warehouse, "1", None))
    assert draft.status_code == 201, draft.text

    answers = []
    for order in (hidden["id"], foreign["id"], str(uuid4())):
        typed = _note(own, warehouse, "1", None)
        for refused in (
            await _create(seller, {**typed, "sales_order": order}),
            await _change(seller, draft.json(), sales_order=order),
        ):
            assert order not in refused.text
            answers.append(
                (refused.status_code, refused.json()["detail"], refused.json()["errors"])
            )
    assert [answer for answer in answers if answer != answers[0]] == []
    assert answers[0][0] == 400
    assert [error["field"] for error in answers[0][2]] == ["sales_order"]
