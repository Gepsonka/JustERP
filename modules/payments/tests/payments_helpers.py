"""Shared helpers for the payments module db tests (issue #61).

Seeds one money tenant (Tenant Admin, Payments User, Payments Manager,
Bank Reconciliation, Visitor) with a compact chart (receivable, income,
payable, expense, bank, clearing) plus a second tenant. Every helper
deletes what it seeds in :func:`cleanup_tenant`.
"""

from __future__ import annotations

import os
import uuid
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from erp_core.deps import RequestContext, get_request_context
from erp_core.sdk import Table
from erp_core.testing import create_app, create_identity_user, delete_identity_user
from erp_payments.guards import register_write_hooks
from fastapi import FastAPI

DEFAULT_DSN = "postgresql://postgres:postgres@127.0.0.1:55433/justerp"

# Direct writes in the guard tests go through the write layer (the guards
# are write hooks, issue #359); test-only shapes stay out of the registry.
ALLOCATION_ROWS = Table(
    "payments.payment_allocation",
    columns=(
        "name",
        "parent_id",
        "parent_field",
        "idx",
        "invoice_type",
        "invoice",
        "invoice_name",
        "allocated_amount",
        "owner_id",
        "version",
        "modified_at",
    ),
    register=False,
)
STATEMENT_LINE_ROWS = Table(
    "payments.bank_statement_line",
    columns=(
        "description",
        "reference",
        "payment_entry",
        "status",
        "matched_amount",
        "version",
        "modified_at",
    ),
    register=False,
)

register_write_hooks()
ADMIN_DSN = os.environ.get("DATABASE_URL")


def _in_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def admin_dsn() -> str:
    if ADMIN_DSN:
        return ADMIN_DSN
    if _in_ci():
        return DEFAULT_DSN
    raise RuntimeError(
        "DATABASE_URL is unset: source the ticket .stack.env before running the"
        " payments db tests (refusing to fall back to the shared dev database)"
    )


async def connect_admin() -> asyncpg.Connection:
    return await asyncpg.connect(admin_dsn())


CHART = (
    ("6000", "Accounts Receivable", "Asset", "receivable", None),
    ("6100", "Sales Income", "Income", "none", None),
    ("6200", "Tax Payable", "Liability", "tax", None),
    ("6300", "Accounts Payable", "Liability", "payable", None),
    ("6400", "Office Expenses", "Expense", "none", None),
    ("6500", "Tax Paid", "Asset", "tax", None),
    ("6700", "Main Bank", "Asset", "bank", None),
    ("6701", "Second Bank", "Asset", "bank", None),
    ("6800", "Payment Clearing", "Asset", "none", None),
    ("6801", "Exchange Gain/Loss Test", "Expense", "none", None),
)


async def make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"pay61-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Pay61 {tag}",
        f"p61-{tag}-{tenant_id.hex[:12]}",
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
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"pay61-{tag}-{user_id.hex}@test.example")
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
    ids: dict[str, UUID] = {}
    for code, name, root_type, account_type, currency in CHART:
        account_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO accounting.account"
            " (id, tenant_id, name, account_code, account_name, root_type, account_type,"
            "  currency, is_group, owner_id, created_by, modified_by)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, false, $9, $9, $9)",
            account_id,
            tenant_id,
            f"ACC-{tag}-{code}",
            f"{tag}-{code}",
            name,
            root_type,
            account_type,
            currency,
            tenant_id,
        )
        ids[code] = account_id
    return ids


async def enable_modules(
    admin: asyncpg.Connection, tenant_id: Any, modules: tuple[str, ...]
) -> None:
    for module in modules:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
            module,
        )


def app_for(member: dict[str, Any], roles: tuple[str, ...]) -> FastAPI:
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
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def create_doc(app: FastAPI, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


async def submit_doc(app: FastAPI, entity: str, doc: dict[str, Any]) -> httpx.Response:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )


async def cancel_doc(app: FastAPI, entity: str, doc: dict[str, Any]) -> httpx.Response:
    return await api_request(
        app,
        "POST",
        f"/api/v1/resource/{entity}/{doc['id']}/actions/cancel",
        json={"version": doc["version"]},
    )


async def patch_doc(
    app: FastAPI, entity: str, doc: dict[str, Any], values: dict[str, Any]
) -> httpx.Response:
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
    amount: str = "100",
    posting_date: str = "2026-02-10",
    currency: str = "USD",
    party: str = "ACME",
    **overrides: Any,
) -> dict[str, Any]:
    party_field = "customer" if entity.endswith("SalesInvoice") else "supplier"
    values: dict[str, Any] = {
        party_field: party,
        "posting_date": posting_date,
        "currency_code": currency,
        "lines": [{"item": "Service", "qty": "1", "rate": amount}],
    }
    values.update(overrides)
    return await create_doc(app, entity, values)


async def submitted_invoice(
    app: FastAPI, entity: str, *, amount: str = "100", **overrides: Any
) -> dict[str, Any]:
    invoice = await seed_invoice(app, entity, amount=amount, **overrides)
    response = await submit_doc(app, entity, invoice)
    assert response.status_code == 200, response.text
    return response.json()


async def create_bank_account(
    app: FastAPI,
    *,
    account: UUID | str,
    bank_name: str = "Main Bank",
    currency: str = "USD",
    active: bool = True,
) -> dict[str, Any]:
    return await create_doc(
        app,
        "payments.BankAccount",
        {
            "bank_name": bank_name,
            "account": str(account),
            "currency_code": currency,
            "active": active,
        },
    )


async def configure_advance(app: FastAPI, account: UUID | str) -> None:
    """Set the tenant's advance/clearing account through the settings API."""
    await configure_payment_settings(app, advance=account)


async def configure_payment_settings(
    app: FastAPI,
    *,
    advance: UUID | str | None = None,
    exchange: UUID | str | None = None,
) -> None:
    """Set payment accounts through the settings API."""
    read = await api_request(app, "GET", "/api/v1/settings/payments.PaymentSettings")
    assert read.status_code == 200, read.text
    settings = read.json()
    values: dict[str, Any] = {"version": settings["version"]}
    if advance is not None:
        values["advance_account"] = str(advance)
    if exchange is not None:
        values["exchange_gain_loss_account"] = str(exchange)
    patched = await api_request(
        app, "PATCH", "/api/v1/settings/payments.PaymentSettings", json=values
    )
    assert patched.status_code == 200, patched.text


async def create_payment(
    app: FastAPI,
    *,
    payment_type: str = "Receive",
    party: str = "ACME",
    amount: str = "100",
    payment_account: UUID | str,
    posting_date: str = "2026-02-15",
    currency: str = "USD",
    reference: str | None = None,
    bank_account: UUID | str | None = None,
    exchange_rate: str | None = None,
    allocations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "payment_type": payment_type,
        "party": party,
        "posting_date": posting_date,
        "payment_account": str(payment_account),
        "amount": amount,
        "currency_code": currency,
    }
    if reference is not None:
        values["reference"] = reference
    if bank_account is not None:
        values["bank_account"] = str(bank_account)
    if exchange_rate is not None:
        values["exchange_rate"] = exchange_rate
    if allocations is not None:
        values["allocations"] = allocations
    return await create_doc(app, "payments.PaymentEntry", values)


def allocation(invoice: dict[str, Any], *, invoice_type: str, amount: str) -> dict[str, Any]:
    return {
        "invoice_type": invoice_type,
        "invoice": invoice["id"],
        "invoice_name": invoice["name"],
        "allocated_amount": amount,
    }


async def fetch_gl(
    admin: asyncpg.Connection, tenant_id: UUID, source: str, source_id: UUID
) -> list[dict[str, Any]]:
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
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = 'replica'")
        for table in (
            "bank_statement_line",
            "bank_statement",
            "bank_account",
            "payment_allocation",
            "payment_entry",
            "payment_settings",
        ):
            await admin.execute(f"DELETE FROM payments.{table} WHERE tenant_id = $1", tenant_id)
        for table in (
            "sales_invoice_line",
            "sales_invoice",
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
    """Change the base currency under posted books, as only SQL can."""
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE invoicing.invoice_settings SET base_currency = $2 WHERE tenant_id = $1",
            tenant_id,
            code,
        )
    finally:
        await admin.close()
