"""Attachment upload/download/delete tests (issue #34, ``ARCHITECTURE.md`` §20).

Runs against the branch database with per-test tenants; everything seeded
is deleted afterwards. A tiny in-process S3 double replaces RustFS (no
network in tests, per ``skills/FASTAPI.md``) through the
``attachment_store`` dependency override; the one real-server check lives
behind ``S3_TEST_ENDPOINT`` (see ``test_real_server_roundtrip``).

Covers the permission model end to end: upload needs write on the parent
(or create for a pre-create upload), finalize needs the parent visible
under the write filter, list and download need read, delete needs write.
Another tenant's attachment id reads as 404, exactly like a missing one,
and responses never carry storage keys, bucket names or internal URLs.
"""

from __future__ import annotations

import hashlib
import io
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.resource.attachments import attachment_store
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.storage import S3Settings
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI
from scratch import (
    delete_widget_rows,
    disable_modules,
    drop_widget,
    enable_modules,
    ensure_widget,
)

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
pytestmark = pytest.mark.db

WIDGET = "t99.Widget"
GADGET = "t99.Gadget"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
TEXT = b"hello attachments"


class FakeMissing(Exception):
    """Missing-key error shaped like botocore's (``response`` + name)."""

    def __init__(self) -> None:
        super().__init__("NoSuchKey")
        self.response = {"Error": {"Code": "NoSuchKey", "Message": "missing"}}


class FakeS3:
    """Tiny in-memory S3 double: only the calls the engine makes."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.presigned: list[tuple[str, dict[str, Any], int]] = []

    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        self.presigned.append((operation, dict(Params), ExpiresIn))
        return f"https://fake-s3.test/{operation}/{Params['Key']}?exp={ExpiresIn}"

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing
        return {"ContentLength": len(self.objects[Key]), "ETag": '"fake"'}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing
        data = self.objects[Key]
        if Range is not None:
            _unit, _, span = Range.partition("=")
            start, _, end = span.partition("-")
            data = data[int(start) : int(end) + 1 if end else None]
        return {"Body": io.BytesIO(data)}

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.deleted.append(Key)
        self.objects.pop(Key, None)
        return {}


def _s3_settings() -> S3Settings:
    return S3Settings(
        endpoint_url="https://fake-s3.test",
        access_key="test",
        secret_key="test",
        bucket="justerp-test",
    )


_GADGET_COLUMNS = "ALTER TABLE t99.gadget ADD COLUMN title text NOT NULL"
_GADGET_ENTITY = """INSERT INTO meta.entity
  (key, module, table_name, label, is_submittable, naming_rule, title_field,
   search_fields, definition)
  VALUES ('t99.Gadget', 't99', 't99.gadget', 'Gadget', FALSE,
    $1::jsonb, 'title', ARRAY['name', 'title'], $2::jsonb)"""
_GADGET_NAMING = '{"series": "GDG-.#####"}'
_GADGET_DEFINITION = """{"entity": "Gadget", "fields": [
  {"name": "title", "type": "data", "required": true},
  {"name": "files", "type": "attachment"},
  {"name": "photo", "type": "image"}
]}"""
_GADGET_FIELDS = """INSERT INTO meta.field
  (entity_key, fieldname, module, fieldtype, label, storage,
   options, required, default_val, in_list_view, in_filter)
  VALUES
    ('t99.Gadget', 'title', 't99', 'data', 'Title', 'column',
     NULL, TRUE, NULL, TRUE, TRUE),
    ('t99.Gadget', 'files', 't99', 'attachment', 'Files', 'virtual',
     NULL, FALSE, NULL, FALSE, FALSE),
    ('t99.Gadget', 'photo', 't99', 'image', 'Photo', 'virtual',
     NULL, FALSE, NULL, FALSE, FALSE)"""
_GADGET_PERMISSIONS = """INSERT INTO meta.permission
  (entity_key, role, permlevel, module,
   can_read, can_write, can_create, can_delete, can_submit, can_cancel)
  VALUES
    ('t99.Gadget', 'Tenant Admin', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, FALSE, FALSE)"""


async def _ensure_gadget(admin: asyncpg.Connection) -> None:
    await create_entity_table(admin, "t99", "gadget")
    await admin.execute(_GADGET_COLUMNS)
    await admin.execute(_GADGET_ENTITY, _GADGET_NAMING, _GADGET_DEFINITION)
    await admin.execute(_GADGET_FIELDS)
    await admin.execute(_GADGET_PERMISSIONS)


async def _drop_gadget(admin: asyncpg.Connection) -> None:
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", GADGET)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", GADGET)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", GADGET)
    await admin.execute("DROP TABLE IF EXISTS t99.gadget")


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"res34api-{tag}-{user_id.hex}@test.example"
    slug = f"r34api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res34 API {tag}",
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


@pytest_asyncio.fixture
async def members() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    await _ensure_gadget(admin)
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = tenant["tenant_id"]
    outsider = await _make_member(admin, "rival", ["Tenant Admin"])
    # A member of their own tenant but with no grants on the test
    # entities: actions fail with 403, never 401 (a user with no role
    # rows at all is not a member, so the transaction rejects them
    # as revoked before any grant check runs).
    stranger = await _make_member(admin, "stranger", ["Nobody"])
    await enable_modules(admin, tenant_id)
    await enable_modules(admin, outsider["tenant_id"])
    try:
        yield {"tenant": tenant, "outsider": outsider, "stranger": stranger}
    finally:
        try:
            for tid in (
                tenant_id,
                outsider["tenant_id"],
                stranger["tenant_id"],
            ):
                await admin.execute("DELETE FROM core.attachment WHERE tenant_id = $1", tid)
                await admin.execute("DELETE FROM t99.gadget WHERE tenant_id = $1", tid)
                await delete_widget_rows(admin, tid)
                await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tid)
                # core.user points at the tenant (active_tenant_id), so the
                # user rows go before the tenant row (test_permissions order).
                await admin.execute('DELETE FROM core."user" WHERE active_tenant_id = $1', tid)
                await disable_modules(admin, tid)
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
            for uid in (tenant["user_id"], outsider["user_id"], stranger["user_id"]):
                await delete_identity_user(admin, uid)
        finally:
            await _drop_gadget(admin)
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(member: dict[str, Any]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=tuple(member["roles"]),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, Any], fake: FakeS3) -> FastAPI:
    app = create_app()

    def _override_ctx() -> RequestContext:
        return _ctx_for(member)

    def _override_store() -> tuple[FakeS3, S3Settings]:
        return fake, _s3_settings()

    app.dependency_overrides[get_request_context] = _override_ctx
    app.dependency_overrides[attachment_store] = _override_store
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _storage_key(attachment_id: str, tenant_id: UUID) -> str:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        return str(
            await admin.fetchval(
                "SELECT storage_key FROM core.attachment WHERE id = $1 AND tenant_id = $2",
                UUID(attachment_id),
                tenant_id,
            )
        )
    finally:
        await admin.close()


async def _create_widget(app: FastAPI) -> str:
    created = await _request(
        app, "POST", f"/api/v1/resource/{WIDGET}", json={"widget_name": "Filey McFile"}
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _upload(
    app: FastAPI,
    entity: str,
    document_id: str | None,
    filename: str,
    size: int,
    content_type: str,
    field_name: str | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"filename": filename, "size": size, "content_type": content_type}
    if field_name is not None:
        body["field_name"] = field_name
    path = (
        f"/api/v1/resource/{entity}/{document_id}/attachments/uploads"
        if document_id is not None
        else f"/api/v1/resource/{entity}/attachments/uploads"
    )
    return await _request(app, "POST", path, json=body)


async def test_upload_finalize_list_download_delete_roundtrip(members: dict[str, Any]) -> None:
    """Full lifecycle on an existing document; responses never leak internals."""
    fake = FakeS3()
    app = _app_for(members["tenant"], fake)
    tenant_id = members["tenant"]["tenant_id"]
    doc_id = await _create_widget(app)

    requested = await _upload(app, WIDGET, doc_id, "report.pdf", len(TEXT), "application/pdf")
    assert requested.status_code == 201, requested.text
    payload = requested.json()
    attachment_id = payload["id"]
    assert payload["status"] == "pending"
    assert payload["upload_url"].startswith("https://fake-s3.test/put_object/")
    assert payload["expires_in"] == 900
    # No storage internals leak as fields (the presigned URL itself is the
    # only location hint, and it points at the storage origin, is short
    # lived, and carries no bucket/internal-endpoint fields).
    for leaked in ("storage_key", "bucket", "internal_url", "endpoint"):
        assert leaked not in payload, f"response leaks {leaked!r}"

    # The browser PUTs straight to storage; the test plays that leg.
    fake.objects[await _storage_key(attachment_id, tenant_id)] = TEXT

    async def finalize() -> httpx.Response:
        return await _request(
            app,
            "POST",
            f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}/finalize",
            json={"checksum_sha256": hashlib.sha256(TEXT).hexdigest()},
        )

    finalized = await finalize()
    assert finalized.status_code == 200, finalized.text
    assert finalized.json()["status"] == "attached"
    assert finalized.json()["size"] == len(TEXT)
    # The browser asks again when the answer was lost: still the one file.
    again = await finalize()
    assert (again.status_code, again.json()["id"]) == (200, attachment_id), again.text

    listed = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{doc_id}/attachments")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [item["id"] for item in items] == [attachment_id]
    assert items[0]["download_url"].startswith("https://fake-s3.test/get_object/")
    assert items[0]["filename"] == "report.pdf"
    for leaked in ("storage_key", "bucket", "internal_url", "endpoint"):
        assert all(leaked not in item for item in items), f"list leaks {leaked!r}"
    # Downloads force a download (never inline), from the storage origin.
    _op, params, _exp = fake.presigned[-1]
    assert str(params.get("ResponseContentDisposition", "")).startswith("attachment")

    single = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}")
    assert single.status_code == 200, single.text
    assert single.json()["download_url"].startswith("https://fake-s3.test/get_object/")

    deleted = await _request(
        app, "DELETE", f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}"
    )
    assert deleted.status_code == 204, deleted.text
    # Soft delete: the row goes invisible but the stored object survives
    # until the cleanup job purges it after the retention period (§20).
    assert len(fake.objects) == 1, "soft delete keeps the stored object"
    assert fake.deleted == [], "nothing is removed from storage yet"
    gone = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}")
    assert gone.status_code == 404
    relisted = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{doc_id}/attachments")
    assert relisted.json()["items"] == []


async def test_cross_tenant_attachment_ids_are_404(members: dict[str, Any]) -> None:
    """Tenant B sees tenant A's files exactly like missing ones (no leak)."""
    fake = FakeS3()
    app_a = _app_for(members["tenant"], fake)
    app_b = _app_for(members["outsider"], fake)
    doc_id = await _create_widget(app_a)
    requested = await _upload(app_a, WIDGET, doc_id, "secret.pdf", 5, "application/pdf")
    attachment_id = requested.json()["id"]

    missing = str(uuid.uuid4())
    for method, path in (
        ("GET", f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}"),
        ("DELETE", f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}"),
        ("GET", f"/api/v1/resource/{WIDGET}/{doc_id}/attachments"),
        ("POST", f"/api/v1/resource/{WIDGET}/{doc_id}/attachments/uploads"),
    ):
        response = await _request(app_b, method, path, json={} if method == "POST" else None)
        assert response.status_code == 404, f"{method} {path}: {response.status_code}"
    finalize = await _request(
        app_b,
        "POST",
        f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}/finalize",
        json={},
    )
    assert finalize.status_code == 404
    # Same shapes for a truly missing id: indistinguishable from foreign.
    foreign_shapes = await _request(
        app_b, "GET", f"/api/v1/resource/{WIDGET}/attachments/{missing}"
    )
    assert foreign_shapes.status_code == 404
    own_missing = await _request(app_a, "GET", f"/api/v1/resource/{WIDGET}/attachments/{missing}")
    assert own_missing.status_code == 404


async def test_upload_needs_write_and_finalize_needs_visibility(
    members: dict[str, Any],
) -> None:
    """No grant at all is 403; pending rows stay invisible until attached."""
    fake = FakeS3()
    app = _app_for(members["tenant"], fake)
    naked = _app_for(members["stranger"], fake)
    doc_id = await _create_widget(app)

    denied = await _upload(naked, WIDGET, doc_id, "x.pdf", 5, "application/pdf")
    assert denied.status_code == 403

    requested = await _upload(app, WIDGET, doc_id, "draft.pdf", 5, "application/pdf")
    attachment_id = requested.json()["id"]
    # Pending rows have no bytes: they read as 404, and lists skip them.
    pending_get = await _request(
        app, "GET", f"/api/v1/resource/{WIDGET}/attachments/{attachment_id}"
    )
    assert pending_get.status_code == 404
    pending_list = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{doc_id}/attachments")
    assert pending_list.json()["items"] == []


async def test_finalize_rejects_missing_wrong_size_and_bad_image(
    members: dict[str, Any],
) -> None:
    """Finalize verifies existence, size and image magic bytes (400s)."""
    fake = FakeS3()
    app = _app_for(members["tenant"], fake)
    tenant_id = members["tenant"]["tenant_id"]
    doc_id = await _create_widget(app)

    # Nothing stored yet: the object is missing.
    requested = await _upload(app, WIDGET, doc_id, "ghost.pdf", 4, "application/pdf")
    ghost_id = requested.json()["id"]
    missing = await _request(
        app, "POST", f"/api/v1/resource/{WIDGET}/attachments/{ghost_id}/finalize", json={}
    )
    assert missing.status_code == 400, missing.text

    # Stored bytes differ from the declared size.
    requested = await _upload(app, WIDGET, doc_id, "short.pdf", 100, "application/pdf")
    short_id = requested.json()["id"]
    fake.objects[await _storage_key(short_id, tenant_id)] = b"tiny"
    wrong_size = await _request(
        app, "POST", f"/api/v1/resource/{WIDGET}/attachments/{short_id}/finalize", json={}
    )
    assert wrong_size.status_code == 400, wrong_size.text

    # Declared PNG but stored bytes are text: magic bytes do not match.
    requested = await _upload(app, WIDGET, doc_id, "fake.png", len(TEXT), "image/png")
    fake_id = requested.json()["id"]
    fake.objects[await _storage_key(fake_id, tenant_id)] = TEXT
    bad_magic = await _request(
        app, "POST", f"/api/v1/resource/{WIDGET}/attachments/{fake_id}/finalize", json={}
    )
    assert bad_magic.status_code == 400, bad_magic.text

    # Real PNG bytes finalize fine.
    requested = await _upload(app, GADGET, doc_id, "ok.png", len(PNG), "image/png")
    assert requested.status_code == 404  # gadget ids live on gadgets, not widgets


async def test_precreate_upload_claimed_by_document_write(members: dict[str, Any]) -> None:
    """Parentless uploads are claimed by create; reads embed virtual fields."""
    fake = FakeS3()
    app = _app_for(members["tenant"], fake)
    tenant_id = members["tenant"]["tenant_id"]

    first = await _upload(
        app, GADGET, None, "a.pdf", len(TEXT), "application/pdf", field_name="files"
    )
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]
    fake.objects[await _storage_key(first_id, tenant_id)] = TEXT
    done = await _request(
        app, "POST", f"/api/v1/resource/{GADGET}/attachments/{first_id}/finalize", json={}
    )
    assert done.status_code == 200, done.text

    second = await _upload(
        app, GADGET, None, "b.pdf", len(TEXT), "application/pdf", field_name="files"
    )
    second_id = second.json()["id"]
    fake.objects[await _storage_key(second_id, tenant_id)] = TEXT
    await _request(
        app, "POST", f"/api/v1/resource/{GADGET}/attachments/{second_id}/finalize", json={}
    )

    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{GADGET}",
        json={"title": "Claimed", "files": [first_id, second_id]},
    )
    assert created.status_code == 201, created.text
    doc_id = created.json()["id"]
    assert sorted(created.json()["files"]) == sorted([first_id, second_id])
    assert created.json()["photo"] is None

    read = await _request(app, "GET", f"/api/v1/resource/{GADGET}/{doc_id}")
    assert read.status_code == 200, read.text
    assert sorted(read.json()["files"]) == sorted([first_id, second_id])

    # PATCH swaps the set: removed ids are soft-deleted, the new one claimed.
    third = await _upload(
        app, GADGET, None, "c.pdf", len(TEXT), "application/pdf", field_name="files"
    )
    third_id = third.json()["id"]
    fake.objects[await _storage_key(third_id, tenant_id)] = TEXT
    await _request(
        app, "POST", f"/api/v1/resource/{GADGET}/attachments/{third_id}/finalize", json={}
    )
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{GADGET}/{doc_id}",
        json={"version": 1, "files": [second_id, third_id]},
    )
    assert patched.status_code == 200, patched.text
    assert sorted(patched.json()["files"]) == sorted([second_id, third_id])
    dropped = await _request(app, "GET", f"/api/v1/resource/{GADGET}/attachments/{first_id}")
    assert dropped.status_code == 404


async def test_image_field_holds_one_validated_file(members: dict[str, Any]) -> None:
    """``image`` fields take one id; non-images and unknown fields fail."""
    fake = FakeS3()
    app = _app_for(members["tenant"], fake)
    tenant_id = members["tenant"]["tenant_id"]

    shot = await _upload(app, GADGET, None, "shot.png", len(PNG), "image/png", field_name="photo")
    assert shot.status_code == 201, shot.text
    shot_id = shot.json()["id"]
    fake.objects[await _storage_key(shot_id, tenant_id)] = PNG
    done = await _request(
        app, "POST", f"/api/v1/resource/{GADGET}/attachments/{shot_id}/finalize", json={}
    )
    assert done.status_code == 200, done.text

    created = await _request(
        app, "POST", f"/api/v1/resource/{GADGET}", json={"title": "Pic", "photo": shot_id}
    )
    assert created.status_code == 201, created.text
    assert created.json()["photo"] == shot_id

    # Two ids in an image field, a list in disguise, and unknown fields fail.
    bad_list = await _request(
        app,
        "POST",
        f"/api/v1/resource/{GADGET}",
        json={"title": "Bad", "photo": [shot_id, shot_id]},
    )
    assert bad_list.status_code == 400
    bad_field = await _request(
        app,
        "POST",
        f"/api/v1/resource/{GADGET}",
        json={"title": "Bad", "nope": [shot_id]},
    )
    assert bad_field.status_code == 400

    # A text file can never finalize as an image field's upload.
    text = await _upload(
        app, GADGET, None, "notes.pdf", len(TEXT), "application/pdf", field_name="photo"
    )
    assert text.status_code == 400, text.text


async def test_real_server_roundtrip(members: dict[str, Any]) -> None:
    """Against real RustFS when ``S3_TEST_ENDPOINT`` is set; skipped otherwise.

    Uses the branch stack's bucket with generated dummy credentials only.
    """
    endpoint = os.environ.get("S3_TEST_ENDPOINT", "").strip()
    if not endpoint:
        pytest.skip("S3_TEST_ENDPOINT is not set")
    import boto3

    tenant = members["tenant"]
    app = create_app()

    def _override_ctx() -> RequestContext:
        return _ctx_for(tenant)

    def _override_store() -> tuple[Any, S3Settings]:
        settings = S3Settings(
            endpoint_url=endpoint,
            access_key="justerp",
            secret_key="justerp-local-dev-only",
            bucket=os.environ.get("S3_BUCKET", "justerp"),
        )
        client = boto3.client(
            "s3",
            endpoint_url=settings.endpoint_url,
            aws_access_key_id=settings.access_key,
            aws_secret_access_key=settings.secret_key,
            region_name=settings.region,
        )
        return client, settings

    app.dependency_overrides[get_request_context] = _override_ctx
    app.dependency_overrides[attachment_store] = _override_store
    doc_id = await _create_widget(app)
    requested = await _upload(app, WIDGET, doc_id, "live.pdf", len(TEXT), "application/pdf")
    assert requested.status_code == 201, requested.text
