"""What the shipped purchasing formats print (issue #526)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import TenantConnection
from erp_core.sdk import build_engine_registries
from erp_core.services import get_service_registry, set_service_registry
from erp_purchasing.fixtures import DEFAULT_FORMATS
from purchasing_helpers import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ORDER = "purchasing.PurchaseOrder"
FORMATS = "/api/v1/m/printing/formats"


@pytest_asyncio.fixture
async def printing(purchasing_tenants: dict[str, Any]) -> AsyncIterator[None]:
    """The module Printing with the shipped formats, enabled for the shop."""
    tenant_id, previous = purchasing_tenants["tenant_id"], get_service_registry()
    await build_engine_registries()
    db = await asyncpg.connect(ADMIN_DSN)
    try:
        await db.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'printing', 'enabled')",
            tenant_id,
        )
        formats = get_service_registry().optional("printing.formats")
        await formats.ensure_defaults(
            TenantConnection(db, tenant_id), tenant_id=tenant_id, formats=DEFAULT_FORMATS
        )
        yield
    finally:
        set_service_registry(previous)
        await db.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
        await db.close()


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


@pytest.mark.usefixtures("printing")
async def test_an_order_names_what_its_reader_may_read(
    purchasing_tenants: dict[str, Any],
) -> None:
    """The supplier for every purchaser, the items for those who may also see the stock."""
    admin = app_for(purchasing_tenants["users"]["admin"], ("Tenant Admin",))
    supplier = await _create(admin, "purchasing.Supplier", {"supplier_name": "Timber Ltd"})
    item = await _create(admin, "inventory.Item", {"item_code": "OAK", "item_name": "Oak board"})
    line = {"item": item["id"], "qty": "2", "rate": "10", "tax_rate": "27"}
    values = {"supplier": supplier["id"], "order_date": "2026-03-01", "lines": [line]}
    order = await _create(admin, ORDER, values)

    async def printed(*roles: str) -> str:
        reader = app_for(purchasing_tenants["users"]["manager"], roles)
        about = {"entity": ORDER, "document_id": order["id"]}
        offered = await api_request(reader, "GET", f"{FORMATS}/choices", params=about)
        [shipped] = offered.json()
        # Printing opens no format: that stays with who keeps them.
        assert (await api_request(reader, "GET", FORMATS)).status_code == 403
        answer = await api_request(
            reader,
            "POST",
            f"{FORMATS}/{shipped['id']}/html",
            json={"entity": ORDER, "document_id": order["id"]},
        )
        assert answer.status_code == 200, answer.text
        return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", answer.json()["html"]))

    with_stock = await printed("Purchase Manager", "Stock User")
    without = await printed("Purchase Manager")
    for text in (with_stock, without):
        assert "Supplier Timber Ltd" in text
        assert order["grand_total"] in text
        assert supplier["id"] not in text
        assert item["id"] not in text
        assert "None" not in text
    assert "Item Quantity" in with_stock
    assert "Oak board" in with_stock
    assert "Item" not in without
    assert "Oak board" not in without
