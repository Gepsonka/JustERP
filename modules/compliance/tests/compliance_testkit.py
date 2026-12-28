"""Shared support for the compliance module tests (issue #71).

Uniquely named on purpose: the test files import their helpers from
here, never from ``conftest`` -- in a combined ``pytest
modules/*/tests`` run ``import conftest`` resolves to another module's
conftest and the helpers vanish.

Hermetic scratch entities under ``t71`` (never a business module): a
submittable ``t71.Person`` with personal email/phone columns, a
``t71.Note`` linking to it (the metadata link graph), and a
``t71.Line`` child table with a personal column.
"""

from __future__ import annotations

import io
import json
import os
import signal
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from erp_compliance.api import compliance_store
from erp_core.deps import RequestContext, get_request_context
from erp_core.storage import S3Settings, attachment_key
from erp_core.testing import create_app, create_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI

__all__ = [
    "ADMIN_DSN",
    "EMAIL",
    "LINE",
    "NOTE",
    "NOTE_TEXT",
    "PERSON",
    "PERSON_PATH",
    "PHONE",
    "RUNS_PATH",
    "SSN",
    "FakeMissing",
    "FakeS3",
    "Sent",
    "_add_user",
    "_enable",
    "_make_member",
    "anonymize",
    "app_for",
    "drop_t71",
    "ensure_t71",
    "execute",
    "person",
    "places_of",
    "previewed",
    "request",
    "storage_key_for",
]

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

PERSON = "t71.Person"
NOTE = "t71.Note"
LINE = "t71.Line"

PERSON_PATH = "/api/v1/resource/t71.Person"
RUNS_PATH = "/api/v1/compliance/anonymizations"

EMAIL = "erase-me-550@example.com"
PHONE = "+36-1-550-0550"
SSN = "550-55-0550"
NOTE_TEXT = "asked for a call at 550-noon"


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
            raise FakeMissing
        return {"ContentLength": len(self.objects[Key]), "ETag": '"fake"'}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing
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
    # Idempotent: a killed run leaves tables and catalog rows behind;
    # dropping first keeps every retry green.
    await drop_t71(admin)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t71")
    await create_entity_table(admin, "t71", "person")
    await admin.execute(
        "ALTER TABLE t71.person ADD COLUMN full_name text,"
        " ADD COLUMN email text, ADD COLUMN phone text,"
        " ADD COLUMN status text NOT NULL DEFAULT 'New'"
    )
    await create_entity_table(admin, "t71", "note")
    await admin.execute("ALTER TABLE t71.note ADD COLUMN body text, ADD COLUMN person uuid")
    await create_entity_table(admin, "t71", "line", parent="person")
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
    await create_identity_user(admin, user_id, email)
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
    await create_identity_user(
        admin, user_id, "comp71-" + tag + "-" + user_id.hex + "@test.example"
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


def person(**values: Any) -> dict[str, Any]:
    return {"full_name": "Somebody", "email": EMAIL, "phone": PHONE, "status": "New", **values}


class Sent:
    """A request with a key, which can be repeated as it was."""

    def __init__(self, app: Any, path: str, body: dict[str, Any]) -> None:
        self.app, self.path, self.body, self.key = app, path, body, uuid.uuid4().hex

    async def send(self) -> httpx.Response:
        headers = {"Idempotency-Key": self.key}
        return await request(self.app, "POST", self.path, json=self.body, headers=headers)

    async def first(self) -> Any:
        answer = await self.send()
        assert answer.status_code in {200, 201, 207}, answer.text
        return answer.json()

    async def gone(self) -> list[dict[str, str]]:
        """The repetition is refused as already done; the records it leads to."""
        answer = await self.send()
        assert answer.status_code == 410, answer.text
        problem = answer.json()
        assert problem["type"] == "answer_gone"
        assert "went through the first time" in problem["detail"]
        records: list[dict[str, str]] = problem["details"]["records"]
        return records


async def previewed(app: Any, scope: dict[str, Any]) -> dict[str, Any]:
    preview = await request(app, "POST", RUNS_PATH + "/preview", json=scope)
    assert preview.status_code == 201, preview.text
    run: dict[str, Any] = preview.json()
    return run


async def execute(app: Any, run: dict[str, Any], scope: dict[str, Any]) -> httpx.Response:
    confirmed = {"run_id": run["id"], "confirmation": run["confirmation"], "scope": scope}
    return await request(app, "POST", RUNS_PATH + "/execute", json=confirmed)


async def places_of(admin: asyncpg.Connection, *values: str) -> set[str]:
    """Every column of the database that shows one of ``values`` in some row."""
    tables = await admin.fetch(
        "SELECT c.oid::regclass::text AS name FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE c.relkind IN ('r', 'p', 'm') AND NOT c.relispartition"
        " AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'"
    )
    found = set()
    for table in tables:
        rows = await admin.fetch(
            f"SELECT DISTINCT field.key FROM {table['name']} AS r,"  # noqa: S608 catalog name
            " jsonb_each_text(to_jsonb(r)) AS field, unnest($1::text[]) AS wanted"
            " WHERE strpos(field.value, wanted) > 0",
            list(values),
        )
        found |= {f"{table['name']}.{row['key']}" for row in rows}
    return found


async def anonymize(app: Any, entity: str, document_id: str) -> None:
    scope = {"kind": "subject", "entity": entity, "document_id": document_id}
    done = await execute(app, await previewed(app, scope), scope)
    assert done.status_code == 200, done.text


@contextmanager
def at_most(seconds: int) -> Iterator[None]:
    """Break off what blocks the whole process; a time limit of asyncio could not."""

    def broken_off(_signal: int, _frame: object) -> None:
        raise TimeoutError(f"still busy after {seconds} seconds")

    before = signal.signal(signal.SIGALRM, broken_off)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)
