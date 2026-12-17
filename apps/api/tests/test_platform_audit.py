"""Platform-created tenants audit their module seeds (issue #357).

``POST /api/v1/platform/tenants`` with ``modules: ["accounting"]`` enables
the module outside any request transaction, and its ``on_install`` seeds the
chart of accounts. The catalog hooks (``ensure_catalog_hooks`` in
``apply_enable_plan``) put the entity audit in place first, so every seeded
account leaves an ``insert`` audit row, even in a process that never read
the catalogue before.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_api.platform import set_auth_user_creator
from erp_core.kernel.audit import audited_tables, unaudit_table
from erp_core.kernel.catalog_hooks import mark_catalog_hooks_stale
from erp_core.testing import create_identity_user, delete_identity_user
from test_platform import ADMIN_DSN, _platform_app, _request

pytestmark = pytest.mark.db

ACCOUNT = "accounting.account"


@pytest_asyncio.fixture
async def created() -> AsyncIterator[dict[str, Any]]:
    users: list[UUID] = []
    state: dict[str, Any] = {"slug": f"pa357-{uuid.uuid4().hex[:10]}"}

    async def fake_auth_user(email: str, password: str) -> str:
        del password
        admin = await asyncpg.connect(ADMIN_DSN)
        try:
            user_id = uuid.uuid4()
            await create_identity_user(admin, user_id, f"{user_id.hex}-{email}"[:255])
            users.append(user_id)
            return str(user_id)
        finally:
            await admin.close()

    set_auth_user_creator(fake_auth_user)
    try:
        yield state
    finally:
        set_auth_user_creator(None)
        admin = await asyncpg.connect(ADMIN_DSN)
        try:
            tenant_id = await admin.fetchval(
                "SELECT id FROM core.tenant WHERE slug = $1", state["slug"]
            )
            if tenant_id is not None:
                await admin.execute(
                    'UPDATE core."user" SET active_tenant_id = NULL WHERE active_tenant_id = $1',
                    tenant_id,
                )
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            for user_id in users:
                await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
                await delete_identity_user(admin, user_id)
        finally:
            await admin.close()


async def test_platform_create_audits_the_seeded_chart(created: dict[str, Any]) -> None:
    # As if this process never loaded the catalogue: only the enable path's
    # catalog hooks can audit the seed.
    unaudit_table(ACCOUNT)
    mark_catalog_hooks_stale()
    assert ACCOUNT not in audited_tables()
    response = await _request(
        _platform_app(),
        "POST",
        "/api/v1/platform/tenants",
        json={
            "slug": created["slug"],
            "admin_email": f"{created['slug']}@example.com",
            "modules": ["accounting"],
        },
    )
    assert response.status_code in (200, 201), response.text
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        tenant_id = await admin.fetchval(
            "SELECT id FROM core.tenant WHERE slug = $1", created["slug"]
        )
        accounts = await admin.fetchval(
            "SELECT count(*) FROM accounting.account WHERE tenant_id = $1", tenant_id
        )
        audited = await admin.fetchval(
            "SELECT count(*) FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = $2 AND action = 'insert'",
            tenant_id,
            ACCOUNT,
        )
    finally:
        await admin.close()
    assert accounts > 0
    assert audited == accounts
