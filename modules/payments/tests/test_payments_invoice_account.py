"""The bank account that invoices show: one active one per currency (issue #527)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from payments_helpers import api_request, app_for, connect_admin, create_doc

pytestmark = pytest.mark.db

BANK_ACCOUNT = "payments.BankAccount"


def _values(tenants: dict[str, Any], name: str, **changes: Any) -> dict[str, Any]:
    return {
        "bank_name": name,
        "account": str(tenants["accounts"]["6700"]),
        "currency_code": "USD",
        "invoice_default": True,
        **changes,
    }


async def _create(app: Any, values: dict[str, Any]) -> Any:
    return await api_request(app, "POST", f"/api/v1/resource/{BANK_ACCOUNT}", json=values)


async def test_a_second_account_for_the_currency_is_refused_by_name(
    payments_tenants: dict[str, Any],
) -> None:
    app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    first = await create_doc(app, BANK_ACCOUNT, _values(payments_tenants, "First"))

    second = await _create(app, _values(payments_tenants, "Second", currency_code="usd"))

    assert second.status_code == 400
    assert second.json()["errors"][0]["field"] == "invoice_default"
    assert second.json()["errors"][0]["code"] == "payments.error.second_invoice_account"
    assert "First" in second.text
    for values in (
        _values(payments_tenants, "Euro", currency_code="EUR"),
        _values(payments_tenants, "Closed", active=False),
        _values(payments_tenants, "Plain", invoice_default=False),
    ):
        assert (await _create(app, values)).status_code == 201
    kept = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{BANK_ACCOUNT}/{first['id']}",
        json={"version": first["version"], "bank_name": "First again"},
    )
    assert kept.status_code == 200, kept.text


async def test_an_account_one_may_not_see_stays_unnamed(
    payments_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    await create_doc(admin_app, BANK_ACCOUNT, _values(payments_tenants, "Secret Bank"))
    connection = await connect_admin()
    try:
        await connection.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'record_rule', $3::jsonb)",
            payments_tenants["tenant_id"],
            BANK_ACCOUNT,
            json.dumps(
                {
                    "entity": BANK_ACCOUNT,
                    "roles": ["Payments Manager"],
                    "apply_to": ["read"],
                    "filter": {"field": "owner_id", "op": "=", "value": "$user.id"},
                }
            ),
        )
    finally:
        await connection.close()
    invalidate_all_cached()
    manager = app_for(payments_tenants["users"]["manager"], ("Payments Manager", "Accounts User"))

    refused = await _create(manager, _values(payments_tenants, "Mine"))

    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "payments.error.hidden_invoice_account"
    assert "Secret" not in refused.text


async def test_a_hidden_bank_name_stays_unnamed(payments_tenants: dict[str, Any]) -> None:
    app = app_for(payments_tenants["users"]["admin"], ("Tenant Admin",))
    await create_doc(app, BANK_ACCOUNT, _values(payments_tenants, "Secret Bank"))
    mine = await create_doc(
        app, BANK_ACCOUNT, _values(payments_tenants, "Mine", invoice_default=False)
    )
    connection = await connect_admin()
    try:
        await connection.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'property_override', $3::jsonb)",
            payments_tenants["tenant_id"],
            BANK_ACCOUNT,
            json.dumps({"field": "bank_name", "property": "permlevel", "value": 5}),
        )
    finally:
        await connection.close()
    invalidate_all_cached()

    refused = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{BANK_ACCOUNT}/{mine['id']}",
        json={"version": mine["version"], "invoice_default": True},
    )

    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "payments.error.hidden_invoice_account"
    assert "Secret" not in refused.text
