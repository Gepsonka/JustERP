"""CRM Customer POC tests (issue #8, ARCHITECTURE.md §6.2, §6.4, §7.3, §7.4).

Needs the shared local database with platform migrations applied and
``erp modules install core`` + ``erp modules install crm`` done (CI's db
job installs every module first). Every test seeds its own tenants and
deletes them afterwards.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import TenantConnection, TenantScopeError
from erp_core.db import close_pool, engine_transaction_for
from erp_core.testing import create_identity_user, delete_identity_user

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL", "postgresql://erp_engine:postgres@127.0.0.1:55433/justerp"
)

pytestmark = pytest.mark.db

_STANDARD_COLUMNS = frozenset(
    {
        "id",
        "tenant_id",
        "name",
        "docstatus",
        "workflow_state",
        "owner_id",
        "created_at",
        "created_by",
        "modified_at",
        "modified_by",
        "version",
        "custom",
        "deleted_at",
    }
)
_CUSTOMER_COLUMNS = frozenset(
    {
        "customer_name",
        "kind",
        "email",
        "phone",
        "tax_id",
        "website",
        "industry",
        "status",
        "tags",
        "notes",
    }
)


async def _connect_admin() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(ADMIN_DSN)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


async def _connect_engine() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(ENGINE_DSN)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database for erp_engine: {exc}")


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    conn = await _connect_admin()
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def _pool_teardown() -> AsyncIterator[None]:
    yield
    await close_pool()


@pytest_asyncio.fixture
async def tenants(admin: asyncpg.Connection) -> AsyncIterator[tuple[UUID, UUID]]:
    """Seed two tenants with one member user each; delete everything after."""
    first = uuid.uuid4()
    second = uuid.uuid4()
    users = [uuid.uuid4(), uuid.uuid4()]
    try:
        for tenant_id, user_id in zip((first, second), users, strict=True):
            slug = f"crm8-{tenant_id.hex[:12]}"
            await create_identity_user(admin, user_id, f"crm8-{user_id.hex}@test.example")
            await admin.execute(
                "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
                tenant_id,
                f"CRM8 {slug}",
                slug,
            )
            await admin.execute(
                'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
                user_id,
                tenant_id,
            )
            role_id = uuid.uuid4()
            await admin.execute(
                "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
                role_id,
                tenant_id,
            )
            await admin.execute(
                "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
                tenant_id,
                user_id,
                role_id,
            )
        yield first, second
    finally:
        for tenant_id in (first, second):
            await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            # Last: the audit triggers on role/user_role fire during teardown,
            # so their rows are cleaned up here too.
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
        for user_id in users:
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        for tenant_id in (first, second):
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        for user_id in users:
            await delete_identity_user(admin, user_id)


async def test_customer_meta_rows_exist(admin: asyncpg.Connection) -> None:
    row = await admin.fetchrow(
        "SELECT table_name, label, is_submittable, naming_rule, title_field,"
        " search_fields, is_active FROM meta.entity WHERE key = $1",
        "crm.Customer",
    )
    assert row is not None
    assert row["table_name"] == "crm.customer"
    assert row["label"] == "Customer"
    assert row["is_submittable"] is False
    assert json.loads(row["naming_rule"]) == {"series": "CUST-.#####"}
    assert row["title_field"] == "customer_name"
    assert list(row["search_fields"]) == ["name", "customer_name", "email"]
    assert row["is_active"] is True

    fields = {
        record["fieldname"]: record
        for record in await admin.fetch(
            "SELECT fieldname, fieldtype, required, in_list_view, in_filter,"
            " default_val, options FROM meta.field WHERE entity_key = $1",
            "crm.Customer",
        )
    }
    assert set(fields) == {
        "customer_name",
        "kind",
        "email",
        "phone",
        "tax_id",
        "website",
        "industry",
        "status",
        "tags",
        "notes",
    }
    assert fields["customer_name"]["required"] is True
    assert fields["customer_name"]["in_list_view"] is True
    assert fields["customer_name"]["in_filter"] is True
    assert fields["status"]["fieldtype"] == "select"
    assert json.loads(fields["status"]["options"]) == {"choices": ["Lead", "Active", "Inactive"]}
    assert json.loads(fields["status"]["default_val"]) == "Lead"
    assert fields["status"]["in_list_view"] is True
    assert fields["status"]["in_filter"] is True

    views = {
        record["key"]: record
        for record in await admin.fetch(
            "SELECT key, entity_key, view_type, layout FROM meta.view WHERE entity_key = $1",
            "crm.Customer",
        )
    }
    assert set(views) == {"crm.Customer.form", "crm.Customer.list", "crm.Customer.kanban"}
    assert views["crm.Customer.form"]["view_type"] == "form"
    assert views["crm.Customer.list"]["view_type"] == "list"
    assert views["crm.Customer.kanban"]["view_type"] == "kanban"
    form_layout = json.dumps(json.loads(views["crm.Customer.form"]["layout"]))
    for stable_id in (
        "tab_details",
        "sec_main",
        "f_customer_name",
        "f_email",
        "f_phone",
        "f_status",
        "sec_notes",
        "f_notes",
    ):
        assert stable_id in form_layout
    list_layout = json.loads(views["crm.Customer.list"]["layout"])
    assert list_layout[0]["table"]["default_sort_field"] == "modified_at"
    assert list_layout[0]["table"]["default_sort_direction"] == "desc"
    list_dump = json.dumps(list_layout)
    for stable_id in ("c_customer_name", "c_email", "c_status"):
        assert stable_id in list_dump


async def test_customer_table_has_standard_columns(admin: asyncpg.Connection) -> None:
    columns = {
        record["column_name"]
        for record in await admin.fetch(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'crm' AND table_name = 'customer'"
        )
    }
    assert columns >= _STANDARD_COLUMNS | _CUSTOMER_COLUMNS
    # The engine isolates tenants by this column (issue #343): every row
    # must carry one.
    nullable = await admin.fetchval(
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_schema = 'crm' AND table_name = 'customer'"
        " AND column_name = 'tenant_id'"
    )
    assert nullable == "NO"


async def test_engine_insert_defaults_status_and_engine_isolates_tenants(
    tenants: tuple[UUID, UUID], _pool_teardown: None
) -> None:
    first, second = tenants
    first_name = f"CUST8-{first.hex[:8]}"
    second_name = f"CUST8-{second.hex[:8]}"

    admin = await _connect_admin()
    try:
        first_user = await admin.fetchval(
            'SELECT id FROM core."user" WHERE active_tenant_id = $1', first
        )
        second_user = await admin.fetchval(
            'SELECT id FROM core."user" WHERE active_tenant_id = $1', second
        )
    finally:
        await admin.close()

    async with engine_transaction_for(
        user_id=str(first_user), tenant_id=str(first), principal_type="user"
    ) as tx:
        created = await tx.connection.fetchrow(
            "INSERT INTO crm.customer (tenant_id, name, customer_name, email)"
            " VALUES ($1, $2, $3, $4) RETURNING id, status",
            first,
            first_name,
            "First Co",
            "first@test.example",
        )
        assert created is not None
        # Column default from migration 0001_init.sql.
        assert created["status"] == "Lead"
        first_id = created["id"]

    async with engine_transaction_for(
        user_id=str(second_user), tenant_id=str(second), principal_type="user"
    ) as tx:
        # Tenant B sees none of tenant A's rows (§6.4): its scoped read is
        # empty, an unscoped read is refused, and so is naming tenant A.
        assert (
            await tx.connection.fetchval(
                "SELECT count(*) FROM crm.customer WHERE tenant_id = $1", second
            )
            == 0
        )
        with pytest.raises(TenantScopeError):
            await tx.connection.fetchval("SELECT count(*) FROM crm.customer")
        with pytest.raises(TenantScopeError):
            await tx.connection.fetchval(
                "SELECT count(*) FROM crm.customer WHERE tenant_id = $1", first
            )
        second_id = await tx.connection.fetchval(
            "INSERT INTO crm.customer (tenant_id, name, customer_name)"
            " VALUES ($1, $2, $3) RETURNING id",
            second,
            second_name,
            "Second Co",
        )
        assert second_id is not None

    async with engine_transaction_for(
        user_id=str(first_user), tenant_id=str(first), principal_type="user"
    ) as tx:
        names = {
            record["name"]
            for record in await tx.connection.fetch(
                "SELECT name FROM crm.customer WHERE tenant_id = $1", first
            )
        }
        assert names == {first_name}

    # Tenant B cannot reach tenant A's row even by its known id: scoped to
    # B it reads nothing, and a lookup by id alone is refused.
    engine = TenantConnection(await _connect_engine(), second)
    try:
        assert (
            await engine.fetchval(
                "SELECT count(*) FROM crm.customer WHERE id = $1 AND tenant_id = $2",
                first_id,
                second,
            )
            == 0
        )
        with pytest.raises(TenantScopeError):
            await engine.fetchval("SELECT count(*) FROM crm.customer WHERE id = $1", first_id)
    finally:
        await engine.unscoped.close()


async def test_customers_service_returns_live_names_for_one_tenant(
    admin: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    """``crm.customers`` (issue #348): Sales reads customer names through it."""
    from erp_crm.service import CustomersService

    first, second = tenants
    live = await admin.fetchval(
        "INSERT INTO crm.customer (tenant_id, name, customer_name)"
        " VALUES ($1, 'CUST-S1', 'Live Co') RETURNING id",
        first,
    )
    deleted = await admin.fetchval(
        "INSERT INTO crm.customer (tenant_id, name, customer_name, deleted_at)"
        " VALUES ($1, 'CUST-S2', 'Gone Co', now()) RETURNING id",
        first,
    )
    service = CustomersService()
    assert await service.names(admin, tenant_id=first, ids=[live, deleted, uuid.uuid4()]) == {
        live: "Live Co"
    }
    assert await service.names(admin, tenant_id=second, ids=[live]) == {}
    assert await service.names(admin, tenant_id=first, ids=[]) == {}
