"""Pilot tenant fixture for the Phase 2 exit criterion (issue #58).

One reusable, deterministic way to create the pilot tenant on any stack:
the tenant enables exactly ``crm``, ``masterdata``, ``inventory``,
``sales`` and ``purchasing`` (strict enablement, dependencies included),
with one user per role and master data created through the supported
paths.

Supported paths only (the point is to prove the setup works):

* tenant, roles and memberships: the same ``core``/``auth`` rows the
  ``erp tenant create`` CLI writes (no Supabase network in pytest: the
  JWT layer is stubbed via ``dependency_overrides`` like the other
  suites);
* module enablement: the activation service
  (:func:`erp_core.modules.lifecycle.apply_enable_plan`), which inserts
  the ``meta.tenant_module`` rows in order and runs ``on_install``
  (the ``Main`` warehouse) — never raw ``INSERT`` into
  ``meta.tenant_module`` without the hooks;
* master data: the real HTTP API as Tenant Admin (customer, supplier,
  items with prices, warehouse, opening stock) — never raw SQL into
  module tables.

Pytest imports this module (``pilot_tenants`` fixture below); the live
Playwright project uses the same steps through
``apps/api/tests/pilot_seed.py`` (prints nothing secret).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest_asyncio
from erp_api.main import create_app
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.activation import plan_enable
from erp_core.modules.features import invalidate_feature_cache
from erp_core.modules.lifecycle import apply_enable_plan
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

#: The pilot enables exactly these modules (strict enablement).
PILOT_MODULES: tuple[str, ...] = (
    "crm",
    "masterdata",
    "inventory",
    "sales",
    "purchasing",
)

#: One user per role (Director covers the big-order approval branch).
PILOT_ROLES: tuple[str, ...] = (
    "Tenant Admin",
    "Sales User",
    "Sales Manager",
    "Purchase User",
    "Purchase Manager",
    "Stock User",
    "Director",
)


def _repo_root() -> Any:
    from pathlib import Path

    return Path(__file__).resolve().parents[3]


def _discover_modules() -> dict[str, Any]:
    """Installed ``Module`` objects for the enable hooks (empty when unavailable)."""
    try:
        from erp_core.modules.discovery import discover_modules

        return dict(discover_modules())
    except Exception:
        return {}


async def make_pilot_tenant(
    admin: asyncpg.Connection, tag: str, slug_prefix: str = "pilot"
) -> dict[str, Any]:
    """Seed one pilot tenant with one user per role (core rows only).

    Module tables are untouched here: enablement and master data go
    through :func:`enable_pilot_modules` and the HTTP API below.
    """
    tenant_id = uuid.uuid4()
    users: dict[str, dict[str, UUID]] = {}
    first_user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        first_user_id,
        f"{slug_prefix}-{tag}-{first_user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Pilot {tag}",
        f"{slug_prefix}-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        first_user_id,
        tenant_id,
    )
    # The first user holds the first role; the rest get their own rows.
    for index, role in enumerate(PILOT_ROLES):
        if index == 0:
            user_id = first_user_id
        else:
            user_id = uuid.uuid4()
            role_slug = role.replace(" ", "-").lower()
            await admin.execute(
                "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
                user_id,
                f"{slug_prefix}-{tag}-{role_slug}-{user_id.hex[:6]}@test.example",
            )
            await admin.execute(
                'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
                user_id,
                tenant_id,
            )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2",
            tenant_id,
            role,
        )
        if role_id is None:
            role_id = await admin.fetchval(
                "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
                uuid.uuid4(),
                tenant_id,
                role,
            )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
        users[role] = {"tenant_id": tenant_id, "user_id": user_id}
    return {"tenant_id": tenant_id, "users": users}


async def enable_pilot_modules(admin: asyncpg.Connection, tenant_id: UUID) -> list[str]:
    """Enable exactly :data:`PILOT_MODULES` through the activation service.

    Runs ``on_install`` (seeds the ``Main`` warehouse) and clears the
    enablement/metadata caches the API reads.
    """
    from erp_core.modules.discovery import load_repo_manifests
    from erp_core.modules.manifest import ModuleManifest

    root = _repo_root()
    manifests: dict[str, ModuleManifest] = load_repo_manifests(root / "modules")
    plan = plan_enable(set(PILOT_MODULES), set(), manifests)
    # The plan must be exactly the pilot set in dependency order.
    assert set(plan.to_enable) == set(PILOT_MODULES), (
        f"pilot enable plan diverged: {sorted(plan.to_enable)}"
    )
    outcome = await apply_enable_plan(
        admin,
        tenant_id=tenant_id,
        plan=plan,
        modules=_discover_modules(),
    )
    clear_module_enabled_cache()
    invalidate_all_cached()
    invalidate_feature_cache()
    return list(outcome.enabled)


async def enabled_modules(admin: asyncpg.Connection, tenant_id: UUID) -> list[str]:
    """Sorted enabled-module names for one tenant (strict-enablement assert)."""
    rows = await admin.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        tenant_id,
    )
    return sorted(str(r["module"]) for r in rows)


def app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    """API app with the request identity overridden (like the other suites)."""
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def api_request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    """One hermetic request against ``app``."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def seed_pilot_masters(admin_app: FastAPI, run_id: str) -> dict[str, dict[str, Any]]:
    """Create pilot master data through the real HTTP API (Tenant Admin).

    Unique codes per run so reruns never collide: the customer, supplier,
    two stock items with USD prices, a pilot warehouse, and opening stock
    for the sales item. Returns the created documents keyed by kind.
    """

    async def _create(entity: str, values: dict[str, Any]) -> dict[str, Any]:
        response = await api_request(admin_app, "POST", f"/api/v1/resource/{entity}", json=values)
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body

    # Masterdata is enabled on the pilot tenant, so stock UOM codes are
    # validated against the seeded reference units (fixtures run through
    # ``on_install``) and document currencies round with their own rules.
    # ``pc`` is the fixture symbol for Piece.
    customer = await _create(
        "crm.Customer", {"customer_name": f"Pilot Customer {run_id}", "status": "Active"}
    )
    supplier = await _create("purchasing.Supplier", {"supplier_name": f"Pilot Supplier {run_id}"})
    item_a = await _create(
        "inventory.Item",
        {
            "item_code": f"PILOT-{run_id}-A",
            "item_name": f"Pilot widget A {run_id}",
            "uom": "pc",
            "is_stock_item": True,
        },
    )
    item_b = await _create(
        "inventory.Item",
        {
            "item_code": f"PILOT-{run_id}-B",
            "item_name": f"Pilot widget B {run_id}",
            "uom": "pc",
            "is_stock_item": True,
        },
    )
    await _create(
        "sales.ItemPrice",
        {"item": item_a["id"], "currency_code": "USD", "price": "42.50"},
    )
    await _create(
        "sales.ItemPrice",
        {"item": item_b["id"], "currency_code": "USD", "price": "15.00"},
    )
    warehouse = await _create(
        "inventory.Warehouse", {"warehouse_name": f"Pilot Warehouse {run_id}"}
    )
    # Opening stock for the sales item only; the purchase item starts at
    # zero so the receipt posts a visible increase.
    entry = await _create(
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-03-01",
            "lines": [{"item": item_a["id"], "qty": "10", "target_warehouse": warehouse["id"]}],
        },
    )
    submitted = await api_request(
        admin_app,
        "POST",
        f"/api/v1/resource/inventory.StockEntry/{entry['id']}/actions/submit",
        json={"version": entry["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    return {
        "customer": customer,
        "supplier": supplier,
        "item_a": item_a,
        "item_b": item_b,
        "warehouse": warehouse,
    }


async def cleanup_pilot_tenant(
    admin: asyncpg.Connection, tenant_id: UUID, user_ids: list[UUID]
) -> None:
    """Delete everything a pilot test seeded for one tenant.

    Submitted sales/purchasing documents and their lines stay (the
    lifecycle guards freeze them, like submitted stock entries), and
    ledger rows stay (``ledger_immutable`` rejects DELETE by design).
    Everything left is tenant-scoped and the tenant itself is deleted,
    so nothing leaks across tests.
    """
    for parent, line in (
        ("delivery_note", "delivery_note_line"),
        ("sales_order", "sales_order_line"),
    ):
        await admin.execute(
            f"DELETE FROM sales.{line} l USING sales.{parent} e"
            " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
            tenant_id,
        )
        await admin.execute(
            f"DELETE FROM sales.{parent} WHERE tenant_id = $1 AND docstatus = 0",
            tenant_id,
        )
    await admin.execute("DELETE FROM sales.quotation_line WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM sales.quotation WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM sales.item_price WHERE tenant_id = $1", tenant_id)
    await admin.execute(
        "DELETE FROM purchasing.purchase_receipt_line l USING purchasing.purchase_receipt e"
        " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM purchasing.purchase_receipt WHERE tenant_id = $1 AND docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM purchasing.purchase_order_line l USING purchasing.purchase_order e"
        " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM purchasing.purchase_order WHERE tenant_id = $1 AND docstatus = 0",
        tenant_id,
    )
    await admin.execute("DELETE FROM purchasing.supplier WHERE tenant_id = $1", tenant_id)
    await admin.execute(
        "DELETE FROM inventory.stock_entry_line l USING inventory.stock_entry e"
        " WHERE l.tenant_id = $1 AND l.parent_id = e.id AND e.docstatus = 0",
        tenant_id,
    )
    await admin.execute(
        "DELETE FROM inventory.stock_entry WHERE tenant_id = $1 AND docstatus = 0",
        tenant_id,
    )
    for table in ("item", "warehouse"):
        await admin.execute(f"DELETE FROM inventory.{table} WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM inventory.reorder_state WHERE tenant_id = $1", tenant_id)
    for table in ("customer", "contact"):
        await admin.execute(f"DELETE FROM crm.{table} WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    for user_id in user_ids:
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    for user_id in user_ids:
        await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
    clear_module_enabled_cache()
    invalidate_all_cached()
    invalidate_feature_cache()
    await close_pool()


@pytest_asyncio.fixture
async def pilot_tenants() -> AsyncIterator[dict[str, Any]]:
    """One pilot tenant (strict modules, one user per role) plus a second tenant."""
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_pilot_tenant(admin, "shop")
    tenant_id = shop["tenant_id"]
    await enable_pilot_modules(admin, tenant_id)
    other = await make_pilot_tenant(admin, "other", slug_prefix="pilot-other")
    await enable_pilot_modules(admin, other["tenant_id"])
    try:
        yield {
            "tenant_id": tenant_id,
            "users": shop["users"],
            "other": other,
        }
    finally:
        try:
            await cleanup_pilot_tenant(
                admin,
                tenant_id,
                [v["user_id"] for v in shop["users"].values()],
            )
            await cleanup_pilot_tenant(
                admin,
                other["tenant_id"],
                [v["user_id"] for v in other["users"].values()],
            )
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await close_pool()
            await admin.close()
