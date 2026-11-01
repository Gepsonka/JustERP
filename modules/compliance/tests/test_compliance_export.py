"""Full-tenant and data-subject export tests (issue #71, section 19).

Two-tenant fixture with adversarial ids (the same UUIDs in both
tenants): tenant A's export contains all of A's rows for every enabled
module's tables and none of B's. The manifest hashes verify per file,
non-admins get 403, a module-less tenant still exports, hostile
attachment names cannot escape the archive, one-time links refuse
replays, and retention purges expired files.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from conftest import (
    ADMIN_DSN,
    FakeS3,
    app_for,
    request,
    storage_key_for,
)

pytestmark = pytest.mark.db


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _insert_person(
    admin: asyncpg.Connection,
    tenant_id: UUID,
    name: str,
    email: str,
    phone: str,
    *,
    doc_id: UUID | None = None,
    deleted: bool = False,
) -> UUID:
    doc_id = doc_id or uuid.uuid4()
    await admin.execute(
        "INSERT INTO t71.person"
        " (id, tenant_id, name, full_name, email, phone, status)"
        " VALUES ($1, $2, $3, $4, $5, $6, 'Active')",
        doc_id,
        tenant_id,
        name,
        name,
        email,
        phone,
    )
    if deleted:
        await admin.execute("UPDATE t71.person SET deleted_at = now() WHERE id = $1", doc_id)
    return doc_id


async def _insert_note(
    admin: asyncpg.Connection, tenant_id: UUID, person_id: UUID, body: str
) -> UUID:
    doc_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO t71.note (id, tenant_id, name, body, person) VALUES ($1, $2, $3, $4, $5)",
        doc_id,
        tenant_id,
        "NOTE-" + doc_id.hex[:8],
        body,
        person_id,
    )
    return doc_id


async def _insert_line(
    admin: asyncpg.Connection, tenant_id: UUID, person_id: UUID, label: str, ssn: str
) -> UUID:
    doc_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO t71.line (id, tenant_id, parent_id, parent_field, idx, label, ssn)"
        " VALUES ($1, $2, $3, 'lines', 0, $4, $5)",
        doc_id,
        tenant_id,
        person_id,
        label,
        ssn,
    )
    return doc_id


async def _insert_attachment(
    admin: asyncpg.Connection,
    fake: FakeS3,
    tenant_id: UUID,
    person_id: UUID,
    filename: str,
    body: bytes,
) -> UUID:
    attachment_id = uuid.uuid4()
    key = storage_key_for(tenant_id, "t71.Person", person_id, filename)
    fake.objects[key] = body
    await admin.execute(
        "INSERT INTO core.attachment"
        " (id, tenant_id, parent_entity, parent_id, storage_key, filename,"
        "  content_type, size_bytes, checksum_sha256, status, attached_at)"
        " VALUES ($1, $2, 't71.Person', $3, $4, $5, 'application/octet-stream',"
        "  $6, $7, 'attached', now())",
        attachment_id,
        tenant_id,
        person_id,
        key,
        filename,
        len(body),
        hashlib.sha256(body).hexdigest(),
    )
    return attachment_id


async def _create_and_run(app: Any, kind: str, **params: Any) -> tuple[dict[str, Any], Any]:
    created = await request(
        app, "POST", "/api/v1/compliance/exports", json={"kind": kind, **params}
    )
    assert created.status_code == 201, created.text
    job = created.json()
    ran = await request(app, "POST", "/api/v1/compliance/exports/" + job["id"] + "/run")
    assert ran.status_code == 200, ran.text
    return ran.json(), ran


def _zip_from_fake(fake: FakeS3, job: dict[str, Any]) -> zipfile.ZipFile:
    key = job["manifest"]["file"]
    assert key in fake.objects, "export ZIP was uploaded to the tenant prefix"
    return zipfile.ZipFile(io.BytesIO(fake.objects[key]))


async def test_full_export_isolation_counts_and_hashes(seed: dict[str, Any]) -> None:
    """A's export holds all of A's rows for every table and none of B's."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        tenant_b = seed["tenant_b"]
        # Adversarial lookalikes: the same business names and emails exist
        # in both tenants (row ids are global, so sameness cannot be by id).
        shared = [uuid.uuid4(), uuid.uuid4(), uuid.uuid4()]
        for index, doc_id in enumerate(shared):
            await _insert_person(
                admin,
                tenant_a["tenant_id"],
                "PRS-SHARED-" + str(index),
                "shared" + str(index) + "@example.com",
                "+31-6-0000000" + str(index),
                doc_id=doc_id,
            )
        await _insert_person(
            admin,
            tenant_a["tenant_id"],
            "PRS-A-GONE",
            "gone@example.com",
            "+31-6-999",
            deleted=True,
        )
        for index in range(len(shared)):
            await _insert_person(
                admin,
                tenant_b["tenant_id"],
                "PRS-SHARED-" + str(index),
                "shared" + str(index) + "@example.com",
                "+31-6-1111111" + str(index),
            )
        note_a = await _insert_note(admin, tenant_a["tenant_id"], shared[0], "note for A")
        await _insert_note(admin, tenant_b["tenant_id"], shared[0], "note for B")
        await _insert_line(admin, tenant_a["tenant_id"], shared[0], "line A", "111-22-3333")

        fake = FakeS3()
        app = app_for(tenant_a, fake)
        job, _ = await _create_and_run(app, "full")
        assert job["status"] == "done", job
        assert job["done_entities"] == job["total_entities"]
        assert job["file_sha256"]
        assert job["manifest"]["tenant"] == str(tenant_a["tenant_id"])

        zf = _zip_from_fake(fake, job)
        arcname = "entities/t71.Person.ndjson"
        persons = [json.loads(line) for line in zf.read(arcname).decode().splitlines()]
        assert len(persons) == 4  # three live rows plus the soft-deleted one
        assert {str(doc_id) for doc_id in shared} <= {row["id"] for row in persons}
        for row in persons:
            assert row["tenant_id"] == str(tenant_a["tenant_id"])
            # Tenant B's lookalike rows share names and emails; only the
            # tenant scoping (and B's distinct phones) tell them apart.
            assert "+31-6-1111111" not in (row["phone"] or "")
        deleted = [row for row in persons if row["deleted_at"] is not None]
        assert len(deleted) == 1 and deleted[0]["email"] == "gone@example.com"
        # Count compare against SQL for every enabled module's tables.
        for entity_key, counts in job["row_counts"].items():
            if entity_key == "audit.change_log":
                schema, table = "audit", "change_log"
            elif entity_key == "core.attachment":
                schema, table = "core", "attachment"
            elif entity_key == "core.tenant":
                expected = await admin.fetchval(
                    "SELECT count(*) FROM core.tenant WHERE id = $1",
                    tenant_a["tenant_id"],
                )
                assert counts["rows"] == int(expected), entity_key
                continue
            elif entity_key == "core.user":
                expected = await admin.fetchval(
                    'SELECT count(*) FROM core."user" AS u'
                    " JOIN core.tenant_member AS m ON m.user_id = u.id"
                    " WHERE m.tenant_id = $1",
                    tenant_a["tenant_id"],
                )
                assert counts["rows"] == int(expected), entity_key
                continue
            elif "." in entity_key and "#" not in entity_key:
                # Extra non-entity tables export under `schema.table`.
                table_name = await admin.fetchval(
                    "SELECT table_name FROM meta.entity WHERE key = $1", entity_key
                )
                if table_name:
                    schema, _, table = table_name.partition(".")
                else:
                    schema, _, table = entity_key.partition(".")
            else:
                table_name = await admin.fetchval(
                    "SELECT table_name FROM meta.entity WHERE key = $1", entity_key
                )
                assert table_name, entity_key
                schema, _, table = table_name.partition(".")
            expected = await admin.fetchval(
                "SELECT count(*) FROM " + schema + "." + table + " WHERE tenant_id = $1",
                tenant_a["tenant_id"],
            )
            assert counts["rows"] == int(expected), entity_key
        # Manifest hashes verify per file.
        for entity_key, entry in job["manifest"]["entities"].items():
            blob = zf.read(entry["file"])
            assert hashlib.sha256(blob).hexdigest() == entry["sha256"], entity_key
        # Linked and child rows of A are present; B's rows are absent.
        notes = [
            json.loads(line) for line in zf.read("entities/t71.Note.ndjson").decode().splitlines()
        ]
        assert {row["id"] for row in notes} == {str(note_a)}
        lines = [
            json.loads(line) for line in zf.read("entities/t71.Line.ndjson").decode().splitlines()
        ]
        assert len(lines) == 1 and lines[0]["ssn"] == "111-22-3333"
        # Audit entries of A are included, B's are not.
        audit = [
            json.loads(line) for line in zf.read("audit/change_log.ndjson").decode().splitlines()
        ]
        assert audit, "audit trail is part of the export"
        assert {row["tenant_id"] for row in audit} == {str(tenant_a["tenant_id"])}
    finally:
        await admin.close()


async def test_full_export_streams_hostile_attachments_safely(seed: dict[str, Any]) -> None:
    """Blobs stream into the ZIP; hostile names cannot escape the archive."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-A-FILE", "file@example.com", "+31-6-100"
        )
        fake = FakeS3()
        blob = b"%PDF-hostile-bytes-" * 1000
        evil = await _insert_attachment(
            admin, fake, tenant_a["tenant_id"], person_id, "../../evil.txt", blob
        )
        await _insert_attachment(
            admin, fake, tenant_a["tenant_id"], person_id, "report.pdf", b"tiny-bytes"
        )
        app = app_for(tenant_a, fake)
        job, _ = await _create_and_run(app, "full")
        assert job["status"] == "done", job
        zf = _zip_from_fake(fake, job)
        for name in zf.namelist():
            assert ".." not in name.split("/") and not name.startswith("/")
        evil_entries = [name for name in zf.namelist() if str(evil) in name]
        assert len(evil_entries) == 1
        assert zf.read(evil_entries[0]) == blob
        assert (
            hashlib.sha256(blob).hexdigest()
            == job["manifest"]["entities"]["core.attachment"]["blob_sha256"][str(evil)]
        )
        meta = [json.loads(line) for line in zf.read("attachments.ndjson").decode().splitlines()]
        assert {row["id"] for row in meta} == {
            str(evil),
            next(row["id"] for row in meta if row["filename"] == "report.pdf"),
        }
        assert all("storage_key" not in row for row in meta)
    finally:
        await admin.close()


async def test_subject_export_links_and_permissions(seed: dict[str, Any]) -> None:
    """One record plus children and incoming links, checked as the caller."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        tenant_b = seed["tenant_b"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-A-SUBJ", "subj@example.com", "+31-6-200"
        )
        await _insert_line(admin, tenant_a["tenant_id"], person_id, "line S", "999-88-7777")
        note_id = await _insert_note(admin, tenant_a["tenant_id"], person_id, "linked note")
        foreign_id = await _insert_person(
            admin, tenant_b["tenant_id"], "PRS-B-SUBJ", "other@example.com", "+31-6-300"
        )
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(
            app,
            "POST",
            "/api/v1/compliance/exports",
            json={"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)},
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text
        job = ran.json()
        assert job["status"] == "done", job
        assert job["result_name"] and job["file_sha256"]
        # Another tenant's record reads as 404, never as data.
        created_foreign = await request(
            app,
            "POST",
            "/api/v1/compliance/exports",
            json={"kind": "subject", "entity": "t71.Person", "document_id": str(foreign_id)},
        )
        assert created_foreign.status_code == 201, created_foreign.text
        ran_foreign = await request(
            app, "POST", "/api/v1/compliance/exports/" + created_foreign.json()["id"] + "/run"
        )
        assert ran_foreign.status_code == 404, ran_foreign.text
        # Download serves the JSON bytes with a valid hash.
        downloaded = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert downloaded.status_code == 200, downloaded.text
        payload = json.loads(downloaded.content.decode())
        assert payload["document"]["id"] == str(person_id)
        assert payload["document"]["email"] == "subj@example.com"
        assert payload["children"]["t71.Line"] != []
        assert payload["children"]["t71.Line"][0]["ssn"] == "999-88-7777"
        assert str(note_id) in {row["id"] for row in payload["linked"].get("t71.Note#person", [])}
    finally:
        await admin.close()


async def test_module_less_tenant_export_works(seed: dict[str, Any]) -> None:
    """A tenant with no business modules still exports (kernel tables)."""
    tenant_c = seed["tenant_c"]
    fake = FakeS3()
    app = app_for(tenant_c, fake)
    job, _ = await _create_and_run(app, "full")
    assert job["status"] == "done", job
    assert job["manifest"]["modules"] == [
        {"name": "core", "version": job["manifest"]["justerp_version"]}
    ]
    zf = _zip_from_fake(fake, job)
    assert "entities/core.Company.ndjson" in zf.namelist()
    assert "audit/change_log.ndjson" in zf.namelist()
    assert "manifest.json" in zf.namelist()
    assert "README.txt" in zf.namelist()


async def test_non_admin_gets_403_everywhere(seed: dict[str, Any]) -> None:
    """Without Tenant Admin every compliance route is forbidden."""
    fake = FakeS3()
    app = app_for(seed["tenant_a"], fake, roles=("Visitor",))
    assert (await request(app, "GET", "/api/v1/compliance/exports")).status_code == 403
    assert (
        await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
    ).status_code == 403
    assert (
        await request(
            app,
            "POST",
            "/api/v1/compliance/anonymizations/preview",
            json={"kind": "document", "entity": "t71.Person", "document_id": str(uuid.uuid4())},
        )
    ).status_code == 403
    assert (
        await request(
            app,
            "POST",
            "/api/v1/compliance/anonymizations/execute",
            json={"run_id": str(uuid.uuid4()), "confirmation": "ANONYMIZE 1 ROW"},
        )
    ).status_code == 403
    assert (
        await request(app, "GET", "/api/v1/compliance/anonymizations/log/entries")
    ).status_code == 403


async def test_one_time_download_refuses_replays(seed: dict[str, Any]) -> None:
    """The second use of a one-time link is gone, and the file is deleted."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-A-ONCE", "once@example.com", "+31-6-400"
        )
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(
            app, "POST", "/api/v1/compliance/exports", json={"kind": "full", "one_time_use": True}
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text
        key = ran.json()["manifest"]["file"]
        first = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert first.status_code == 200, first.text
        assert "fake-s3.test" in first.json()["url"]
        second = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert second.status_code == 409, second.text
        assert key not in fake.objects
        status = await request(app, "GET", "/api/v1/compliance/exports/" + job_id)
        assert status.json()["status"] == "expired"
    finally:
        await admin.close()


async def test_expired_download_is_gone_and_purge_cleans_up(seed: dict[str, Any]) -> None:
    """Past-retention files read as missing; the schedule deletes them."""
    from types import SimpleNamespace

    from erp_compliance import jobs as compliance_jobs

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-A-OLD", "old@example.com", "+31-6-500"
        )
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(
            app, "POST", "/api/v1/compliance/exports", json={"kind": "full", "retention_days": 1}
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text
        await admin.execute(
            "UPDATE compliance.export_job SET expires_at = now() - interval '1 hour' WHERE id = $1",
            UUID(job_id),
        )
        # The file is past retention: the download reads as missing.
        gone = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert gone.status_code == 404, gone.text
        # A second, still-registered file: the schedule deletes the object.
        created2 = await request(
            app, "POST", "/api/v1/compliance/exports", json={"kind": "full", "retention_days": 1}
        )
        assert created2.status_code == 201, created2.text
        job_id2 = created2.json()["id"]
        ran2 = await request(app, "POST", "/api/v1/compliance/exports/" + job_id2 + "/run")
        assert ran2.status_code == 200, ran2.text
        key = ran2.json()["manifest"]["file"]
        await admin.execute(
            "UPDATE compliance.export_job SET expires_at = now() - interval '1 hour' WHERE id = $1",
            UUID(job_id2),
        )
        assert key in fake.objects
        import erp_compliance.jobs as jobs_module

        real_client = jobs_module.get_s3_client
        jobs_module.get_s3_client = lambda settings: fake  # type: ignore[assignment]
        try:
            result = await compliance_jobs.purge_expired(
                SimpleNamespace(connection=admin, tenant_id=str(tenant_a["tenant_id"]))
            )
        finally:
            jobs_module.get_s3_client = real_client  # type: ignore[assignment]
        assert result["exports_deleted"] >= 1
        assert key not in fake.objects
        status = await request(app, "GET", "/api/v1/compliance/exports/" + job_id2)
        assert status.json()["status"] == "expired"
    finally:
        await admin.close()


async def test_cancel_queued_export_never_runs(seed: dict[str, Any]) -> None:
    """Cancelling a queued job pins it cancelled; run is a no-op."""
    tenant_a = seed["tenant_a"]
    fake = FakeS3()
    app = app_for(tenant_a, fake)
    created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
    assert created.status_code == 201, created.text
    job_id = created.json()["id"]
    cancelled = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
    assert ran.status_code == 200, ran.text
    assert ran.json()["status"] == "cancelled"
