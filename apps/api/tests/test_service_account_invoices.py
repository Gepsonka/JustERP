"""Invoices that a service account creates (issues #412, #527).

The customer's details come from CRM with the rights of whoever saves, so an
account needs scopes on the customer and the address. The company, which says who
issues the invoice, stays with people.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from account_world import CUSTOMER, AccountWorld, account_world
from erp_core.modules.features import invalidate_feature_cache
from pilot_fixture import api_request

pytestmark = pytest.mark.db

INVOICE, ADDRESS = "invoicing.SalesInvoice", "crm.Address"
RESOURCE = "/api/v1/resource"
READ_CUSTOMER = {"entity": CUSTOMER, "actions": ["read"]}
READ_ADDRESS = {"entity": ADDRESS, "actions": ["read"]}


@pytest_asyncio.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AccountWorld]:
    async with account_world(monkeypatch) as made:
        await made.admin.executemany(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
            [(made.tenant_id, module) for module in ("accounting", "invoicing")],
        )
        invalidate_feature_cache(str(made.tenant_id))
        address = await api_request(
            made.person(),
            "POST",
            f"{RESOURCE}/{ADDRESS}",
            json={
                "customer": made.shop["masters"]["customer"]["id"],
                "address_line1": "Main street 1",
                "city": "Town",
            },
        )
        assert address.status_code == 201, address.text
        try:
            yield made
        finally:
            # The tenant's clean-up knows neither of them.
            for table in (
                "invoicing.sales_invoice_tax",
                "invoicing.sales_invoice_line",
                "invoicing.sales_invoice",
                "crm.address",
            ):
                await made.admin.execute(
                    f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608 - names above
                    made.tenant_id,
                )


async def _invoice(world: AccountWorld, *scopes: dict[str, Any]) -> dict[str, Any]:
    account = await world.account([{"entity": INVOICE, "actions": ["create", "read"]}, *scopes])
    customer = world.shop["masters"]["customer"]
    created = await account.call(
        "POST",
        f"{RESOURCE}/{INVOICE}",
        json={
            "customer": customer["customer_name"],
            "customer_id": customer["id"],
            "posting_date": "2026-03-02",
            "lines": [{"item": "Widget", "qty": "1", "rate": "10"}],
        },
    )
    assert created.status_code == 201, created.text
    invoice: dict[str, Any] = created.json()
    return invoice


async def test_the_address_needs_scopes_on_customer_and_address(world: AccountWorld) -> None:
    assert (await _invoice(world))["party_city"] is None
    assert (await _invoice(world, READ_CUSTOMER))["party_city"] is None
    assert (await _invoice(world, READ_ADDRESS))["party_city"] is None
    assert (await _invoice(world, READ_CUSTOMER, READ_ADDRESS))["party_city"] == "Town"


async def test_the_company_stays_with_people(world: AccountWorld) -> None:
    for action in ("read", "write"):
        refused = await world.create([{"entity": "core.Company", "actions": [action]}])
        assert refused.status_code == 400, refused.text
