"""Pytest fixtures for the compliance module tests (issue #71).

Hermetic scratch entities under ``t71`` (never a business module): a
submittable ``t71.Person`` with personal email/phone columns, a
``t71.Note`` linking to it (the metadata link graph), and a
``t71.Line`` child table with a personal column. Two tenants (A and B)
with Tenant Admin members plus a module-less tenant C; ``compliance``
and ``t71`` are enabled per tenant (strict enablement reads
``meta.tenant_module``, exactly like production).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest_asyncio
from erp_api.main import create_app
from erp_compliance.api import compliance_store
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.storage import S3Settings, attachment_key
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

PERSON = "t71.Person"
NOTE = "t71.Note"
LINE = "t71.Line"


class FakeS3:
    """Tiny in-memory S3 double: only the calls the engine makes."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.presigned: list[tuple[str, dict[str, Any], int]] = []

    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        self.presigned.append((operation, dict(Params), ExpiresIn))
        return "https://fake-s3.test/" + operation + "/" + Params["Key"] + "?exp=" + str(ExpiresIn)

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing()
        return {"ContentLength": len(self.objects[Key]), "ETag": '"fake"'}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing()
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket: str, Key: str, Body: Any, ContentType: str = "") -> dict[str, Any]:
        if hasattr(Body, "read"):
            Body.seek(0)
            data = Body.read()
        else:
            data = bytes(Body)
        self.objects[Key] = data
        return {"ETag": '"fake"'}

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.deleted.append(Key)
        self.objects.pop(Key, None)
        return {}


class FakeMissing(Exception):
    """Missing-key error shaped like botocore's (never raised to callers)."""


def _s3_settings() -> S3Settings:
    return S3Settings(
        endpoint_url="https://fake-s3.test",
        access_key="fake",
        secret_key="fake",
        bucket="justerp-test",
        region="us-east-1",
    )


_PERSON_DEFINITION = json.dumps(
    {
        "entity": "Person",
        "module": "t71",
        "table": "t71.person",
        "label": "Person",
        "submittable": True,
        "naming": {"series": "PRS-.#####"},
        "fields": [
            {"name": "full_name", "type": "data", "required": True},
            {"name": "email", "type": "data", "personal_data": True},
            {"name": "phone", "type": "data", "personal_data": True},
            {
                "name": "status",
                "type": "select",
                "options": {"choices": ["New", "Active"]},
                "default": "New",
            },
            {"name": "lines", "type": "table", "target": "t71.Line", "storage": "virtual"},
        ],
    }
)

_NOTE_DEFINITION = json.dumps(
    {
        "entity": "Note",
        "module": "t71",
        "table": "t71.note",
        "label": "Note",
        "naming": {"series": "NOTE-.#####"},
        "fields": [
            {"name": "body", "type": "text"},
            {"name": "person", "type": "link", "target": "t71.Person", "required": True},
        ],
    }
)

_LINE_DEFINITION = json.dumps(
    {
        "entity": "Line",
        "module": "t71",
        "table": "t71.line",
        "label": "Line",
        "is_child": True,
        "fields": [
            {"name": "label", "type": "data"},
            {"name": "ssn", "type": "data", "personal_data": True},
        ],
    }
)


async def ensure_t71(admin: asyncpg.Connection) -> None:
    """Create the ``t71`` scratch catalog rows, tables and grants."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t71")
    await admin.execute("SELECT core.create_entity_table('t71', 'person', false)")
    await admin.execute(
        "ALTER TABLE t71.person ADD COLUMN full_name text,"
        " ADD COLUMN email text, ADD COLUMN phone text,"
        " ADD COLUMN status text NOT NULL DEFAULT 'New'"
    )
    await admin.execute("SELECT core.create_entity_table('t71', 'note', false)")
    await admin.execute("ALTER TABLE t71.note ADD COLUMN body text, ADD COLUMN person uuid")
    await admin.execute("SELECT core.create_entity_table('t71', 'line', true)")
    await admin.execute("ALTER TABLE t71.line ADD COLUMN label text, ADD COLUMN ssn text")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_child, is_submittable, naming_rule,"
        "  title_field, definition)"
        " VALUES"
        " ('t71.Person', 't71', 't71.person', 'Person', FALSE, TRUE,"
        "  '{\"series\": \"PRS-.#####\"}', 'full_name', $1::jsonb),"
        " ('t71.Note', 't71', 't71.note', 'Note', FALSE, FALSE,"
        '  \'{"series": "NOTE-.#####"}\', NULL, $2::jsonb),'
        " ('t71.Line', 't71', 't71.line', 'Line', TRUE, FALSE,"
        "  NULL, NULL, $3::jsonb)",
        _PERSON_DEFINITION,
        _NOTE_DEFINITION,
        _LINE_DEFINITION,
    )
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage,"
        "  options, required, personal_data, in_list_view, in_filter)"
        " VALUES"
        " ('t71.Person', 'full_name', 't71', 'data', 'Full name', 'column',"
        "  NULL, TRUE, FALSE, TRUE, TRUE),"
        " ('t71.Person', 'email', 't71', 'data', 'Email', 'column',"
        "  NULL, FALSE, TRUE, FALSE, FALSE),"
        " ('t71.Person', 'phone', 't71', 'data', 'Phone', 'column',"
        "  NULL, FALSE, TRUE, FALSE, FALSE),"
        " ('t71.Person', 'status', 't71', 'select', 'Status', 'column',"
        '  \'{"choices": ["New", "Active"]}\', FALSE, FALSE, TRUE, TRUE),'
        " ('t71.Person', 'lines', 't71', 'table', 'Lines', 'virtual',"
        "  NULL, FALSE, FALSE, FALSE, FALSE),"
        " ('t71.Note', 'body', 't71', 'text', 'Body', 'column',"
        "  NULL, FALSE, FALSE, FALSE, FALSE),"
        " ('t71.Note', 'person', 't71', 'link', 'Person', 'column',"
        "  NULL, TRUE, FALSE, FALSE, FALSE),"
        " ('t71.Line', 'label', 't71', 'data', 'Label', 'column',"
        "  NULL, FALSE, FALSE, FALSE, FALSE),"
        " ('t71.Line', 'ssn', 't71', 'data', 'SSN', 'column',"
        "  NULL, FALSE, TRUE, FALSE, FALSE)"
    )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES"
        " ('t71.Person', 'Tenant Admin', 0, 't71',"
        "  TRUE, TRUE, TRUE, TRUE, TRUE, TRUE),"
        " ('t71.Person', 'Sales User', 0, 't71', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE),"
        " ('t71.Note', 'Tenant Admin', 0, 't71',"
        "  TRUE, TRUE, TRUE, TRUE, TRUE, TRUE),"
        " ('t71.Note', 'Sales User', 0, 't71', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE),"
        " ('t71.Line', 'Tenant Admin', 0, 't71',"
        "  TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)"
    )


async def drop_t71(admin: asyncpg.Connection) -> None:
    """Remove every ``t71`` scratch catalog row and table."""
    for entity in ("t71.Person", "t71.Note", "t71.Line"):
        await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", entity)
        await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", entity)
        await admin.execute("DELETE FROM meta.entity WHERE key = $1", entity)
    await admin.execute("DROP TABLE IF EXISTS t71.line")
    await admin.execute("DROP TABLE IF EXISTS t71.note")
    await admin.execute("DROP TABLE IF EXISTS t71.person")


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = "comp71-" + tag + "-" + user_id.hex + "@test.example"
    slug = "c71-" + tag + "-" + tenant_id.hex[:12]
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        "Compliance71 " + tag,
        slug,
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


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, Any]:
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        "comp71-" + tag + "-" + user_id.hex + "@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
        uuid.uuid4(),
        tenant_id,
        role,
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
    )
    assert role_id is not None
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": [role]}


async def _enable(admin: asyncpg.Connection, tenant_id: UUID, *modules: str) -> None:
    for module in modules:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')"
            " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'enabled'",
            tenant_id,
            module,
        )


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    """Two tenants with data plus a module-less tenant; cleaned up afterwards."""
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_t71(admin)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    tenant_c = await _make_member(admin, "c", ["Tenant Admin"])
    # A non-admin member of tenant A (for the 403 tests).
    visitor_a = await _add_user(admin, tenant_a["tenant_id"], "a-visitor", "Visitor")
    await _enable(admin, tenant_a["tenant_id"], "compliance", "t71")
    await _enable(admin, tenant_b["tenant_id"], "compliance", "t71")
    await _enable(admin, tenant_c["tenant_id"], "compliance")
    try:
        yield {
            "tenant_a": tenant_a,
            "tenant_b": tenant_b,
            "tenant_c": tenant_c,
            "visitor_a": visitor_a,
        }
    finally:
        try:
            tenants = (tenant_a, tenant_b, tenant_c)
            # Scratch tables first: TRUNCATE bypasses the lifecycle delete
            # guard (non-draft scratch rows cannot be hard-deleted); they
            # exist only for these tests, and tenants here are per-test.
            for table in ("t71.line", "t71.note", "t71.person"):
                with contextlib.suppress(asyncpg.UndefinedTableError):
                    await admin.execute("TRUNCATE " + table)
            # The append-only log rejects every DELETE (cascaded or not), so
            # clean it with replication-role bypass, tenant-scoped, restored
            # immediately afterwards.
            await admin.execute("SET session_replication_role = replica")
            try:
                for tenant in tenants:
                    await admin.execute(
                        "DELETE FROM compliance.anonymization_log WHERE tenant_id = $1",
                        tenant["tenant_id"],
                    )
            finally:
                await admin.execute("SET session_replication_role = DEFAULT")
            for tenant in tenants:
                for table in (
                    "core.company",
                    "core.naming_counter",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                    "audit.change_log",
                    "compliance.export_job",
                    # Log rows cascade from their run (the log is append-only:
                    # updates and deletes are rejected, so never delete directly).
                    "compliance.anonymization_run",
                ):
                    with contextlib.suppress(asyncpg.UndefinedTableError):
                        await admin.execute(
                            "DELETE FROM " + table + " WHERE tenant_id = $1",
                            tenant["tenant_id"],
                        )
            # All tenant user rows first -- including users individual tests
            # added after the fixture members -- then tenants, then auth
            # identities. Anything left pointing at a scratch tenant blocks
            # its delete through fk_user_active_tenant_id.
            leftover: list[UUID] = []
            for tenant in tenants:
                rows = await admin.fetch(
                    'SELECT id FROM core."user" WHERE active_tenant_id = $1',
                    tenant["tenant_id"],
                )
                leftover.extend(row["id"] for row in rows)
            for user_id in leftover:
                await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            for tenant in tenants:
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for user_id in leftover:
                await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        finally:
            await drop_t71(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()
    # The compliance side channel has its own pool (never the request
    # pool): same per-test lifecycle, or foreign-loop connections leak
    # into the next test and fail under concurrency.
    from erp_compliance.common import close_side_pool

    await close_side_pool()


@pytest_asyncio.fixture(autouse=True)
async def _test_deadline() -> AsyncIterator[None]:
    """Bound every test: a lock-wait regression fails instead of hanging."""
    async with asyncio.timeout(300):
        yield


def _ctx_for(member: dict[str, Any], roles: tuple[str, ...] = ("Tenant Admin",)) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def app_for(
    member: dict[str, Any],
    fake: FakeS3,
    roles: tuple[str, ...] = ("Tenant Admin",),
) -> FastAPI:
    """API app with auth and the S3 store overridden (FakeS3, no network)."""
    app = create_app()

    def _override_ctx() -> RequestContext:
        return _ctx_for(member, roles)

    def _override_store() -> tuple[FakeS3, S3Settings]:
        return fake, _s3_settings()

    app.dependency_overrides[get_request_context] = _override_ctx
    app.dependency_overrides[compliance_store] = _override_store
    return app


async def request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    """One ASGI request against the test app.

    App exceptions propagate (like the repo's other suites) so handler
    bugs fail loudly; pass ``expect_server_error=True`` for the rare
    test that asserts the production 500 response itself.
    """
    raise_app = not kwargs.pop("expect_server_error", False)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def storage_key_for(tenant_id: UUID, entity: str, doc_id: UUID, filename: str) -> str:
    """Server-side storage key for a fixture attachment."""
    return attachment_key(str(tenant_id), entity, str(doc_id), filename)
