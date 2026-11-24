"""Shared helpers for the Hungary tax pack tests (issue #63)."""

from __future__ import annotations

import os
import uuid
from typing import Any
from uuid import UUID

import asyncpg

#: The CI job's local stack address (the default DSN there IS the stack).
DEFAULT_DSN = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"

ADMIN_DSN = os.environ.get("DATABASE_URL")


def admin_dsn() -> str:
    """Resolve the test database URL without falling back to a shared dev DB."""
    if ADMIN_DSN:
        return ADMIN_DSN
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        return DEFAULT_DSN
    raise RuntimeError(
        "DATABASE_URL is unset: source the ticket .stack.env before running the tax_hu db tests"
    )


async def connect_admin() -> asyncpg.Connection:
    return await asyncpg.connect(admin_dsn())


async def make_tenant(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    """Seed one Tenant Admin tenant with the tax pack enabled."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"taxhu-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Tax HU {tag}",
        f"taxhu-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        uuid.uuid4(),
        tenant_id,
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    for module in ("core", "tax_hu"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
            tenant_id,
            module,
        )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def cleanup_tenant(admin: asyncpg.Connection, tenant_id: UUID, user_id: UUID) -> None:
    """Delete one scratch tenant and its tax pack rows."""
    for table in ("tax_rate", "tax_category", "tax_settings"):
        await admin.execute(f"DELETE FROM tax_hu.{table} WHERE tenant_id = $1", tenant_id)
    has_accounts = await admin.fetchval("SELECT to_regclass('accounting.account')")
    if has_accounts is not None:
        await admin.execute("DELETE FROM accounting.account WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
