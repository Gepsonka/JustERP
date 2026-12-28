"""A receipt never tells whether an order exists that the person may not read (#529)."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from purchasing_helpers import ADMIN_DSN, api_request, app_for
from test_purchasing_permissions import ORDER, RECEIPT, _create, _seed_masters

pytestmark = pytest.mark.db

BUYER = ("Purchase User", "Stock User")


async def _only_own_orders(tenant_id: Any) -> None:
    """Buyers read the orders they made, and no others."""
    rule = {
        "entity": ORDER,
        "roles": list(BUYER),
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


async def _order(app: Any, masters: dict[str, dict[str, Any]]) -> dict[str, Any]:
    line = {"item": masters["item"]["id"], "qty": "1"}
    return await _create(
        app,
        ORDER,
        {"supplier": masters["supplier"]["id"], "order_date": "2026-03-01", "lines": [line]},
    )


async def test_hidden_foreign_and_unknown_orders_are_refused_alike(
    purchasing_tenants: dict[str, Any],
) -> None:
    owner = app_for(purchasing_tenants["users"]["admin"], ("Tenant Admin",))
    masters = await _seed_masters(owner, tag="HID")
    hidden = await _order(owner, masters)
    stranger = app_for(purchasing_tenants["other"], ("Tenant Admin",))
    foreign = await _order(stranger, await _seed_masters(stranger, tag="FOR"))
    await _only_own_orders(purchasing_tenants["tenant_id"])
    buyer = app_for(purchasing_tenants["users"]["buyer"], BUYER)
    own = await _order(buyer, masters)
    typed = {
        "supplier": masters["supplier"]["id"],
        "purchase_order": own["id"],
        "posting_date": "2026-03-02",
        "warehouse": masters["warehouse"]["id"],
        "lines": [
            {
                "item": masters["item"]["id"],
                "qty": "1",
                "purchase_order_line": own["lines"][0]["id"],
            }
        ],
    }
    draft = await _create(buyer, RECEIPT, typed)

    path = f"/api/v1/resource/{RECEIPT}"
    answers = []
    for order in (hidden["id"], foreign["id"], str(uuid4())):
        change = {"version": draft["version"], "purchase_order": order}
        for refused in (
            await api_request(buyer, "POST", path, json={**typed, "purchase_order": order}),
            await api_request(buyer, "PATCH", f"{path}/{draft['id']}", json=change),
        ):
            assert order not in refused.text
            answers.append(
                (refused.status_code, refused.json()["detail"], refused.json()["errors"])
            )
    assert [answer for answer in answers if answer != answers[0]] == []
    assert answers[0][0] == 400
    assert [error["field"] for error in answers[0][2]] == ["purchase_order"]
