"""Shared helpers for the invoicing module db tests (issue #60).

Seeds one tenant with roles and a compact chart of accounts (receivable,
income, tax payable, payable, expense, tax receivable) so the posting
fallbacks resolve without tenant configuration; every helper deletes
what it seeds in :func:`cleanup_tenant`.
"""

from __future__ import annotations

import os
import uuid
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from erp_core.deps import RequestContext, get_request_context
from erp_core.testing import create_app, create_identity_user, delete_identity_user
from fastapi import FastAPI

#: The CI job's local stack address (the default DSN there IS the stack).
DEFAULT_DSN = "postgresql://postgres:postgres@127.0.0.1:55433/justerp"

#: Module-level value only: resolving without a URL is lazy so collection and
#: the non-db tests work everywhere (the CI job sets no DATABASE_URL).
ADMIN_DSN = os.environ.get("DATABASE_URL")


def _in_ci() -> bool:
    """Whether this process runs in CI (where the default DSN is the stack)."""
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def admin_dsn() -> str:
    """Resolve the test database URL, or refuse to guess across stacks.

    A developer machine without the ticket ``.stack.env`` must never fall
    back to the default (shared) dev database; CI has no URL in the
    per-module job, and there the default DSN *is* the job's stack, so it
    stays allowed. Resolved lazily so importing the helpers (and
    collecting the non-db tests) never touches the environment.
    """
    if ADMIN_DSN:
        return ADMIN_DSN
    if _in_ci():
        return DEFAULT_DSN
    raise RuntimeError(
        "DATABASE_URL is unset: source the ticket .stack.env before running the"
        " invoicing db tests (refusing to fall back to the shared dev database)"
    )


async def connect_admin() -> asyncpg.Connection:
    """Open a privileged test connection (raises when the DSN is unresolved)."""
    return await asyncpg.connect(admin_dsn())


#: The compact chart every billing tenant gets (code, name, root, type).
CHART = (
    ("6000", "Accounts Receivable", "Asset", "receivable"),
    ("6100", "Sales Income", "Income", "none"),
    ("6200", "Tax Payable", "Liability", "tax"),
    ("6300", "Accounts Payable", "Liability", "payable"),
    ("6400", "Office Expenses", "Expense", "none"),
    ("6500", "Tax Paid", "Asset", "tax"),
)


async def make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    """Seed one tenant with one member user holding ``roles``."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"inv60-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Inv60 {tag}",
        f"i60-{tag}-{tenant_id.hex[:12]}",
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
    await create_identity_user(admin, user_id, f"inv60-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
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
    return {"tenant_id": tenant_id, "user_id": user_id}


async def seed_chart(admin: asyncpg.Connection, tenant_id: UUID, *, tag: str) -> dict[str, UUID]:
    """Insert the compact chart for one tenant and return code -> id."""
    ids: dict[str, UUID] = {}
    for code, name, root_type, account_type in CHART:
        account_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO accounting.account"
            " (id, tenant_id, name, account_code, account_name, root_type, account_type,"
            "  is_group, owner_id, created_by, modified_by)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, false, $8, $8, $8)",
            account_id,
            tenant_id,
            f"ACC-{tag}-{code}",
            f"{tag}-{code}",
            name,
            root_type,
            account_type,
            tenant_id,
        )
        ids[code] = account_id
    return ids


def app_for(member: dict[str, Any], roles: tuple[str, ...]) -> FastAPI:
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


async def create_account(
    app: FastAPI,
    *,
    code: str,
    name: str,
    root_type: str,
    account_type: str = "none",
    is_group: bool = False,
    currency: str | None = None,
) -> dict[str, Any]:
    """Create one chart account through the API (Tenant Admin in tests)."""
    values: dict[str, Any] = {
        "account_code": code,
        "account_name": name,
        "root_type": root_type,
        "account_type": account_type,
        "is_group": is_group,
    }
    if currency is not None:
        values["currency"] = currency
    return await create_doc(app, "accounting.Account", values)


async def submit_doc(app: FastAPI, entity: str, doc: dict[str, Any]) -> httpx.Response:
    """Submit a draft, carrying the version the create returned."""
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )


async def cancel_doc(app: FastAPI, entity: str, doc: dict[str, Any]) -> httpx.Response:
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


async def seed_invoice(
    app: FastAPI,
    entity: str,
    *,
    posting_date: str = "2026-02-10",
    lines: list[dict[str, Any]],
    tax_rate: str = "0",
    **overrides: Any,
) -> dict[str, Any]:
    """Create an invoice draft with one party, currency and lines."""
    party_field = "customer" if entity.endswith("SalesInvoice") else "supplier"
    values: dict[str, Any] = {
        party_field: "ACME",
        "posting_date": posting_date,
        "currency_code": "USD",
        "lines": [{**line, "tax_rate": line.get("tax_rate", tax_rate)} for line in lines],
    }
    values.update(overrides)
    return await create_doc(app, entity, values)


async def fetch_gl(
    admin: asyncpg.Connection, tenant_id: UUID, source: str, source_id: UUID
) -> list[dict[str, Any]]:
    """Read one voucher's ledger rows, originals and reversals, in order."""
    rows = await admin.fetch(
        "SELECT account, debit, credit, transaction_currency, transaction_amount,"
        " exchange_rate, party_type, party, is_reversal"
        " FROM accounting.gl_entry"
        " WHERE tenant_id = $1 AND source_entity = $2 AND source_id = $3"
        " ORDER BY created_at, id",
        tenant_id,
        source,
        source_id,
    )
    return [dict(row) for row in rows]


async def cleanup_tenant(admin: asyncpg.Connection, tenant_id: UUID, user_ids: list[UUID]) -> None:
    """Delete everything a test seeded for one tenant.

    Runs as superuser with row triggers disabled (transaction-local):
    ledger rows are append-only, submitted documents freeze and posted
    accounts guard their deletes by design (§20), so scratch tenants are
    removed wholesale instead of row by row. The tenant itself is deleted
    last, so nothing leaks across tests.
    """
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = 'replica'")
        for table in (
            "sales_invoice_tax",
            "sales_invoice_line",
            "sales_invoice",
            "purchase_invoice_tax",
            "purchase_invoice_line",
            "purchase_invoice",
            "invoice_settings",
        ):
            await admin.execute(f"DELETE FROM invoicing.{table} WHERE tenant_id = $1", tenant_id)
        for table in (
            "gl_entry",
            "gl_entry_balance",
            "journal_entry_line",
            "journal_entry",
            "fiscal_period",
            "fiscal_year",
            "account",
        ):
            await admin.execute(f"DELETE FROM accounting.{table} WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM inventory.stock_ledger_entry_balance WHERE tenant_id = $1", tenant_id
        )
        await admin.execute(
            "DELETE FROM inventory.stock_ledger_entry WHERE tenant_id = $1", tenant_id
        )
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


async def change_base_behind_the_guard(tenant_id: UUID, code: str) -> None:
    """What a tenant could do before #443: change the base under posted books."""
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE invoicing.invoice_settings SET base_currency = $2 WHERE tenant_id = $1",
            tenant_id,
            code,
        )
    finally:
        await admin.close()
