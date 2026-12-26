"""Engine tests for the attachment lifecycle (issue #34).

Runs against the branch database with an in-process fake S3 (no network):
``FakeS3`` implements exactly the client surface the engine uses
(presign/head/get/delete). The one real-server round trip lives in
``test_attachments_s3.py`` and only runs when ``S3_TEST_ENDPOINT`` is set.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import attachments, errors
from erp_core.storage import S3Settings

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
pytestmark = pytest.mark.db

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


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
        self.fail_delete = False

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
        if self.fail_delete:
            raise ConnectionError("storage down")
        self.deleted.append(Key)
        self.objects.pop(Key, None)
        return {}


def _settings(**overrides: Any) -> attachments.AttachmentSettings:
    return dataclasses.replace(attachments.AttachmentSettings(), **overrides)


@pytest.fixture
def s3() -> FakeS3:
    return FakeS3()


@pytest.fixture
def s3_settings() -> S3Settings:
    return S3Settings(
        endpoint_url="https://fake-s3.test",
        access_key="test",
        secret_key="test",
        bucket="justerp-test",
    )


@pytest_asyncio.fixture
async def connection() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Attachments {tenant_id.hex[:8]}",
        f"att-{tenant_id.hex[:12]}",
    )
    try:
        yield connection
    finally:
        await connection.execute("DELETE FROM core.attachment WHERE tenant_id = $1", tenant_id)
        await connection.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await connection.close()


@pytest_asyncio.fixture
async def tenant(connection: asyncpg.Connection) -> UUID:
    row_id = await connection.fetchval(
        "SELECT id FROM core.tenant WHERE slug LIKE 'att-%' ORDER BY created_at DESC LIMIT 1"
    )
    assert row_id is not None
    return UUID(str(row_id))


async def _request(
    connection: asyncpg.Connection,
    s3: FakeS3,
    s3_settings: S3Settings,
    tenant_id: UUID,
    **overrides: Any,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "tenant_id": tenant_id,
        "parent_entity": "t99.Widget",
        "parent_id": uuid.uuid4(),
        "field_name": None,
        "filename": "invoice.pdf",
        "size": 4,
        "content_type": "application/pdf",
        "uploaded_by": uuid.uuid4(),
        "s3": s3,
        "s3_settings": s3_settings,
    }
    params.update(overrides)
    return await attachments.request_upload(connection, **params)


async def _store(
    s3: FakeS3, connection: asyncpg.Connection, upload: dict[str, Any], data: bytes
) -> None:
    key = s3.presigned[-1][1]["Key"]
    assert upload["upload_url"].endswith(f"exp={attachments.DEFAULT_URL_EXPIRY_SECONDS}")
    s3.objects[key] = data


def test_sanitize_filename() -> None:
    assert attachments.sanitize_filename("../../etc/passwd") == "passwd"
    assert attachments.sanitize_filename("C:\\temp\\a b.pdf") == "a b.pdf"
    assert attachments.sanitize_filename("a\u202eb.exe") == "ab.exe"
    assert attachments.sanitize_filename("a\x00b.pdf") == "ab.pdf"
    assert attachments.sanitize_filename("...") == "file"
    assert attachments.sanitize_filename("") == "file"
    with pytest.raises(errors.ValidationError):
        attachments.sanitize_filename(None)


def test_sniff_image_type() -> None:
    assert attachments.sniff_image_type(PNG) == "image/png"
    assert attachments.sniff_image_type(JPEG) == "image/jpeg"
    assert attachments.sniff_image_type(b"GIF89a" + b"\x00" * 10) == "image/gif"
    assert attachments.sniff_image_type(b"RIFF\x00\x00\x00\x00WEBP" + b"\x00") == "image/webp"
    assert attachments.sniff_image_type(b"%PDF-1.4 fake") is None


def test_storage_object_name_is_server_generated() -> None:
    first = attachments.storage_object_name("invoice.pdf")
    second = attachments.storage_object_name("invoice.pdf")
    assert first != second
    assert "invoice" not in first
    assert first.endswith(".pdf")


async def test_request_upload_creates_pending_row(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    upload = await _request(connection, s3, s3_settings, tenant)
    row = await connection.fetchrow(
        "SELECT * FROM core.attachment WHERE id = $1", UUID(upload["id"])
    )
    assert row is not None
    assert row["status"] == "pending"
    assert row["tenant_id"] == tenant
    assert row["filename"] == "invoice.pdf"
    assert "invoice.pdf" not in s3.presigned[-1][1]["Key"]
    assert upload["upload_url"].startswith("https://fake-s3.test/put_object/")


async def test_request_upload_rejects_bad_input(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    with pytest.raises(errors.ValidationError):
        await _request(connection, s3, s3_settings, tenant, size=-1)
    with pytest.raises(errors.ValidationError):
        await _request(
            connection,
            s3,
            s3_settings,
            tenant,
            size=attachments.DEFAULT_MAX_BYTES + 1,
        )
    with pytest.raises(errors.ValidationError):
        await _request(connection, s3, s3_settings, tenant, content_type="application/x-evil")
    with pytest.raises(errors.ValidationError):
        await _request(
            connection,
            s3,
            s3_settings,
            tenant,
            content_type="application/pdf",
            image_only=True,
        )


async def test_finalize_verifies_size_and_checksum(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    upload = await _request(connection, s3, s3_settings, tenant, size=4)
    await _store(s3, connection, upload, b"data")
    with pytest.raises(errors.ValidationError):
        await attachments.finalize_upload(
            connection,
            tenant_id=tenant,
            attachment_id=upload["id"],
            s3=s3,
            s3_settings=s3_settings,
            checksum_sha256="0" * 64,
        )
    done = await attachments.finalize_upload(
        connection,
        tenant_id=tenant,
        attachment_id=upload["id"],
        s3=s3,
        s3_settings=s3_settings,
        checksum_sha256=hashlib.sha256(b"data").hexdigest(),
    )
    assert done.status == "attached"
    assert done.checksum_sha256 == hashlib.sha256(b"data").hexdigest()


async def test_finalize_rejects_missing_and_wrong_size(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    upload = await _request(connection, s3, s3_settings, tenant, size=4)
    with pytest.raises(errors.ValidationError):
        await attachments.finalize_upload(
            connection,
            tenant_id=tenant,
            attachment_id=upload["id"],
            s3=s3,
            s3_settings=s3_settings,
        )
    await _store(s3, connection, upload, b"too long")
    with pytest.raises(errors.ValidationError):
        await attachments.finalize_upload(
            connection,
            tenant_id=tenant,
            attachment_id=upload["id"],
            s3=s3,
            s3_settings=s3_settings,
        )


async def test_finalize_validates_image_magic_bytes(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    upload = await _request(
        connection,
        s3,
        s3_settings,
        tenant,
        filename="photo.png",
        size=len(PNG),
        content_type="image/png",
    )
    await _store(s3, connection, upload, PNG)
    done = await attachments.finalize_upload(
        connection,
        tenant_id=tenant,
        attachment_id=upload["id"],
        s3=s3,
        s3_settings=s3_settings,
        image_only=True,
    )
    assert done.status == "attached"

    evil = await _request(
        connection,
        s3,
        s3_settings,
        tenant,
        filename="evil.png",
        size=14,
        content_type="image/png",
    )
    await _store(s3, connection, evil, b"<html>evil</html>")
    with pytest.raises(errors.ValidationError):
        await attachments.finalize_upload(
            connection,
            tenant_id=tenant,
            attachment_id=evil["id"],
            s3=s3,
            s3_settings=s3_settings,
            image_only=True,
        )


async def test_cross_tenant_id_is_404(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    upload = await _request(connection, s3, s3_settings, tenant, size=4)
    other = uuid.uuid4()
    with pytest.raises(errors.NotFound):
        await attachments.download_attachment(
            connection,
            tenant_id=other,
            attachment_id=upload["id"],
            s3=s3,
            s3_settings=s3_settings,
        )
    with pytest.raises(errors.NotFound):
        await attachments.finalize_upload(
            connection,
            tenant_id=other,
            attachment_id=upload["id"],
            s3=s3,
            s3_settings=s3_settings,
        )
    with pytest.raises(errors.NotFound):
        await attachments.delete_attachment(connection, tenant_id=other, attachment_id=upload["id"])


async def test_list_and_download_mint_fresh_urls(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    parent = uuid.uuid4()
    upload = await _request(connection, s3, s3_settings, tenant, parent_id=parent, size=4)
    await _store(s3, connection, upload, b"data")
    await attachments.finalize_upload(
        connection,
        tenant_id=tenant,
        attachment_id=upload["id"],
        s3=s3,
        s3_settings=s3_settings,
    )
    items = await attachments.list_attachments(
        connection,
        tenant_id=tenant,
        parent_entity="t99.Widget",
        parent_id=parent,
        s3=s3,
        s3_settings=s3_settings,
    )
    assert len(items) == 1
    assert items[0]["filename"] == "invoice.pdf"
    assert "storage_key" not in items[0]
    assert "bucket" not in items[0]
    single = await attachments.download_attachment(
        connection,
        tenant_id=tenant,
        attachment_id=upload["id"],
        s3=s3,
        s3_settings=s3_settings,
    )
    assert single["download_url"].startswith("https://fake-s3.test/get_object/")
    get_params = s3.presigned[-1][1]
    assert get_params["ResponseContentDisposition"].startswith("attachment;")


async def test_claim_and_soft_delete(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    upload = await _request(connection, s3, s3_settings, tenant, parent_id=None, size=4)
    await _store(s3, connection, upload, b"data")
    parent = uuid.uuid4()
    claimed = await attachments.claim_attachments(
        connection,
        tenant_id=tenant,
        parent_entity="t99.Widget",
        parent_id=parent,
        field_name="files",
        attachment_ids=[upload["id"]],
    )
    assert claimed == [upload["id"]]
    items = await attachments.list_attachments(
        connection,
        tenant_id=tenant,
        parent_entity="t99.Widget",
        parent_id=parent,
        s3=s3,
        s3_settings=s3_settings,
        field_name="files",
    )
    assert len(items) == 1
    await attachments.delete_attachment(connection, tenant_id=tenant, attachment_id=upload["id"])
    assert (
        await attachments.list_attachments(
            connection,
            tenant_id=tenant,
            parent_entity="t99.Widget",
            parent_id=parent,
            s3=s3,
            s3_settings=s3_settings,
        )
        == []
    )


async def test_claim_rejects_foreign_rows(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    upload = await _request(connection, s3, s3_settings, tenant, parent_id=uuid.uuid4(), size=4)
    await _store(s3, connection, upload, b"data")
    await attachments.finalize_upload(
        connection,
        tenant_id=tenant,
        attachment_id=upload["id"],
        s3=s3,
        s3_settings=s3_settings,
    )
    # A file of another document, which the caller may not see, answers like an unknown id.
    answers = []
    for wanted in (upload["id"], str(uuid.uuid4())):
        with pytest.raises(errors.ValidationError) as refused:
            await attachments.claim_attachments(
                connection,
                tenant_id=tenant,
                parent_entity="t99.Widget",
                parent_id=uuid.uuid4(),
                field_name="files",
                attachment_ids=[wanted],
            )
        said = f"{refused.value} {refused.value.field_errors}"
        assert wanted in said
        answers.append(said.replace(wanted, "ID"))
    assert answers[0] == answers[1]
    with pytest.raises(errors.ValidationError):
        await attachments.claim_attachments(
            connection,
            tenant_id=tenant,
            parent_entity="t99.Widget",
            parent_id=uuid.uuid4(),
            field_name="files",
            attachment_ids=["not-a-uuid"],
        )


async def test_purge_pending_deleted_and_orphans(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    settings = _settings(pending_ttl_hours=0, retention_days=0, cleanup_batch=10)
    await connection.execute(
        """CREATE TABLE IF NOT EXISTS public.att_purge_parent (
               id uuid PRIMARY KEY, tenant_id uuid NOT NULL,
               deleted_at timestamptz)"""
    )
    live_parent = uuid.uuid4()
    await connection.execute(
        "INSERT INTO public.att_purge_parent (id, tenant_id) VALUES ($1, $2)",
        live_parent,
        tenant,
    )
    kept = await _request(connection, s3, s3_settings, tenant, parent_id=live_parent, size=4)
    await _store(s3, connection, kept, b"data")
    await attachments.finalize_upload(
        connection,
        tenant_id=tenant,
        attachment_id=kept["id"],
        s3=s3,
        s3_settings=s3_settings,
    )
    stale_parent = uuid.uuid4()
    stale = await _request(connection, s3, s3_settings, tenant, parent_id=stale_parent, size=4)
    await _store(s3, connection, stale, b"data")
    await attachments.finalize_upload(
        connection,
        tenant_id=tenant,
        attachment_id=stale["id"],
        s3=s3,
        s3_settings=s3_settings,
    )
    await connection.execute(
        "UPDATE core.attachment SET created_at = now() - interval '2 hours' WHERE id = $1",
        UUID(stale["id"]),
    )
    gone = await _request(connection, s3, s3_settings, tenant, parent_id=None, size=4)
    await connection.execute(
        "UPDATE core.attachment SET created_at = now() - interval '2 hours' WHERE id = $1",
        UUID(gone["id"]),
    )
    doomed = await _request(connection, s3, s3_settings, tenant, parent_id=uuid.uuid4(), size=4)
    await attachments.delete_attachment(connection, tenant_id=tenant, attachment_id=doomed["id"])
    await connection.execute(
        "UPDATE core.attachment SET deleted_at = now() - interval '2 days' WHERE id = $1",
        UUID(doomed["id"]),
    )

    async def resolve(entity: str) -> tuple[str, str] | None:
        return ("public", "att_purge_parent") if entity == "t99.Widget" else None

    stats = await attachments.purge_attachments(
        connection,
        tenant_id=tenant,
        s3=s3,
        s3_settings=s3_settings,
        settings=settings,
        resolve_parent_table=resolve,
    )
    # The attached row with a live parent is kept; the one pointing at a
    # missing parent is an orphan; the parentless pending row and the
    # soft-deleted row purge by age.
    assert stats == {"pending": 1, "orphans": 1, "deleted": 1, "skipped": 0}
    remaining = await connection.fetchval(
        "SELECT count(*) FROM core.attachment WHERE tenant_id = $1", tenant
    )
    assert remaining == 1
    kept_row = await connection.fetchrow(
        "SELECT status FROM core.attachment WHERE id = $1", UUID(kept["id"])
    )
    assert kept_row is not None
    assert kept_row["status"] == "attached"
    await connection.execute("DROP TABLE public.att_purge_parent")


async def test_purge_skips_row_when_storage_fails(
    connection: asyncpg.Connection, s3: FakeS3, s3_settings: S3Settings, tenant: UUID
) -> None:
    settings = _settings(pending_ttl_hours=0, retention_days=0, cleanup_batch=10)
    upload = await _request(connection, s3, s3_settings, tenant, size=4)
    await connection.execute(
        "UPDATE core.attachment SET created_at = now() - interval '2 hours' WHERE id = $1",
        UUID(upload["id"]),
    )
    s3.fail_delete = True
    stats = await attachments.purge_attachments(
        connection,
        tenant_id=tenant,
        s3=s3,
        s3_settings=s3_settings,
        settings=settings,
    )
    assert stats == {"pending": 0, "orphans": 0, "deleted": 0, "skipped": 1}
    assert (
        await connection.fetchval(
            "SELECT count(*) FROM core.attachment WHERE tenant_id = $1", tenant
        )
        == 1
    )
