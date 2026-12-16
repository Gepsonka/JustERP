"""Shared fixtures for the accounting module db tests (issue #59).

One bookkeeping tenant (Tenant Admin, Accounts User, Accounts Manager,
Visitor) plus a second tenant — the same shape as the inventory suites.
Every test deletes what it seeds.
"""

from __future__ import annotations

import os
import uuid
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from erp_accounting.guards import register_write_hooks
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk import Table
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

# Direct writes in the guard tests go through the write layer, like every
# engine and module write: the table guards are write hooks (issue #359),
# so a raw SQL write would bypass them. Test-only shapes stay out of the
# process-wide table registry.
GL_ENTRY_TABLE = Table(
    "accounting.gl_entry",
    columns=(
        "name",
        "account",
        "posting_date",
        "debit",
        "credit",
        "source_entity",
        "source_id",
        "is_reversal",
        "reversal_of",
        "transaction_currency",
        "transaction_amount",
        "exchange_rate",
        "fiscal_year",
        "owner_id",
    ),
    register=False,
)
ACCOUNT_TABLE = Table(
    "accounting.account",
    columns=(
        "name",
        "account_code",
        "account_name",
        "root_type",
        "parent_account",
        "is_group",
        "disabled",
        "currency",
        "deleted_at",
        "owner_id",
        "version",
        "modified_at",
    ),
    register=False,
)
FISCAL_YEAR_TABLE = Table(
    "accounting.fiscal_year",
    columns=(
        "name",
        "year_name",
        "start_date",
        "end_date",
        "is_closed",
        "deleted_at",
        "owner_id",
        "version",
        "modified_at",
    ),
    register=False,
)
FISCAL_PERIOD_TABLE = Table(
    "accounting.fiscal_period",
    columns=(
        "name",
        "fiscal_year",
        "period_name",
        "start_date",
        "end_date",
        "is_closed",
        "deleted_at",
        "owner_id",
        "version",
        "modified_at",
    ),
    register=False,
)

register_write_hooks()


async def make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    """Seed one tenant with one member user holding ``roles``."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"acc59-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Acc59 {tag}",
        f"a59-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    """Add one more user with one role to an existing tenant."""
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"acc59-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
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
    return {"tenant_id": tenant_id, "user_id": user_id}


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


async def create_doc(app: FastAPI, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    """Create a document, asserting the 201 (the happy-path shorthand)."""
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def submit_entry(app: FastAPI, entity: str, doc: dict[str, Any]) -> httpx.Response:
    """Submit a draft, carrying the version the create returned.

    Hard-coding ``{"version": 1}`` breaks the moment any hook or route
    between create and submit touches the row (the platform version-bump
    trigger, #274); carrying the version keeps the submit exact.
    """
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )


async def cancel_entry(app: FastAPI, entity: str, doc: dict[str, Any]) -> httpx.Response:
    """Cancel a submitted document, carrying the version the submit returned."""
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{doc['id']}/actions/cancel",
        json={"version": doc["version"]},
    )


async def patch_doc(
    app: FastAPI, entity: str, doc: dict[str, Any], values: dict[str, Any]
) -> httpx.Response:
    """PATCH a document, carrying its current version plus ``values``."""
    return await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/{entity}/{doc['id']}",
        json={"version": doc["version"], **values},
    )


async def delete_doc(app: FastAPI, entity: str, doc: dict[str, Any]) -> httpx.Response:
    """DELETE a document, carrying its current version."""
    return await api_request(
        app,
        "DELETE",
        f"/api/v1/resource/{entity}/{doc['id']}",
        json={"version": doc["version"]},
    )


async def cleanup_tenant(admin: asyncpg.Connection, tenant_id: UUID, user_ids: list[UUID]) -> None:
    """Delete everything a test seeded for one tenant.

    Runs as superuser with row triggers disabled (transaction-local):
    ledger rows are append-only and posted accounts, closed periods and
    submitted documents guard their deletes by design (§20), so scratch
    tenants are removed wholesale instead of row by row. The tenant
    itself is deleted last, so nothing leaks across tests.
    """
    # Test cleanup runs as superuser with row triggers disabled
    # (transaction-local): ledger rows are append-only and posted
    # accounts/closed periods guard their deletes by design (§20), so
    # scratch tenants are removed wholesale instead of row by row.
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = 'replica'")
        await admin.execute(
            "DELETE FROM accounting.journal_entry_line WHERE tenant_id = $1", tenant_id
        )
        await admin.execute("DELETE FROM accounting.journal_entry WHERE tenant_id = $1", tenant_id)
        for table in (
            "gl_entry",
            "gl_entry_balance",
            "fiscal_period",
            "fiscal_year",
            "account",
        ):
            await admin.execute(f"DELETE FROM accounting.{table} WHERE tenant_id = $1", tenant_id)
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
        await delete_identity_user(admin, user_id)
    clear_module_enabled_cache()
    invalidate_all_cached()
    await close_pool()
