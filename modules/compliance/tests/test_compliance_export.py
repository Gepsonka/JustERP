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
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from compliance_testkit import (
    ADMIN_DSN,
    FakeS3,
    _add_user,
    _enable,
    app_for,
    request,
    storage_key_for,
)
from erp_compliance import service
from erp_compliance.service import _config_as_code_payload
from erp_core.kernel.audit import audited_tables, unaudit_table
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk import Table, TenantConnection, audit_table, insert

pytestmark = pytest.mark.db


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _preview(app: Any, scope: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    response = await request(app, "POST", "/api/v1/compliance/anonymizations/preview", json=scope)
    assert response.status_code == 201, response.text
    _PREVIEWED[response.json()["id"]] = scope
    return response.status_code, response.json()


#: What each run was previewed for: the person confirms what the page shows.
_PREVIEWED: dict[str, dict[str, Any]] = {}


def _confirmed(run_id: str, confirmation: str) -> dict[str, Any]:
    return {"run_id": run_id, "confirmation": confirmation, "scope": _PREVIEWED[run_id]}


async def _execute(app: Any, run_id: str, confirmation: str) -> Any:
    return await request(
        app,
        "POST",
        "/api/v1/compliance/anonymizations/execute",
        json=_confirmed(run_id, confirmation),
    )


_PERSON = Table(
    "t71.person",
    columns=("id", "name", "full_name", "email", "phone", "status"),
    register=False,
)


@pytest.fixture(autouse=True)
def _forget_person_audit() -> Iterator[None]:
    """Leave the process's audited tables as this module found them."""
    audited_before = _PERSON.name in audited_tables()
    yield
    if not audited_before:
        unaudit_table(_PERSON)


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
    # Through the write layer, so the row is audited like an API write
    # (t71.Person is an entity: the compiler registers it on first use; the
    # autouse fixture below unregisters it again if this module did it).
    audit_table(_PERSON)
    await insert(
        TenantConnection(admin, tenant_id),
        _PERSON,
        {
            "id": doc_id,
            "name": name,
            "full_name": name,
            "email": email,
            "phone": phone,
            "status": "Active",
        },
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
        assert len(deleted) == 1
        assert deleted[0]["email"] == "gone@example.com"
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
        assert len(lines) == 1
        assert lines[0]["ssn"] == "111-22-3333"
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
            assert ".." not in name.split("/")
            assert not name.startswith("/")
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
        assert (job["done_entities"], job["total_entities"]) == (1, 1)
        assert job["result_name"]
        assert job["file_sha256"]
        # The answer says who the file is about.
        assert job["record"]["id"] == str(person_id)
        assert job["record"]["title"] or job["record"]["name"]
        # Nothing is queued for another tenant's record, a made-up one, a deleted
        # one or an unknown entity (#570): all read as 404.
        gone_id = await _insert_person(
            admin,
            tenant_a["tenant_id"],
            "PRS-A-GONE",
            "gone@example.com",
            "+31-6-400",
            deleted=True,
        )
        jobs = "SELECT count(*) FROM compliance.export_job WHERE tenant_id = $1"
        queued = await admin.fetchval(jobs, tenant_a["tenant_id"])
        for entity, unknown in (
            ("t71.Person", foreign_id),
            ("t71.Person", uuid.uuid4()),
            ("t71.Person", gone_id),
            ("t71.Nothing", person_id),
        ):
            refused = await request(
                app,
                "POST",
                "/api/v1/compliance/exports",
                json={"kind": "subject", "entity": entity, "document_id": str(unknown)},
            )
            assert refused.status_code == 404, refused.text
        assert await admin.fetchval(jobs, tenant_a["tenant_id"]) == queued
        # A queued job is no pass: the run reads the record again.
        for later in (foreign_id, gone_id):
            waiting = await request(
                app,
                "POST",
                "/api/v1/compliance/exports",
                json={"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)},
            )
            assert waiting.status_code == 201, waiting.text
            await admin.execute(
                "UPDATE compliance.export_job"
                " SET params = jsonb_set(params, '{document_id}', to_jsonb($2::text))"
                " WHERE id = $1",
                UUID(waiting.json()["id"]),
                str(later),
            )
            ran = await request(
                app, "POST", "/api/v1/compliance/exports/" + waiting.json()["id"] + "/run"
            )
            assert ran.status_code == 404, ran.text
            # And gives nothing out: a job that had read it would be done.
            url = "/api/v1/compliance/exports/" + waiting.json()["id"]
            job = await request(app, "GET", url)
            assert job.json()["status"] == "failed", job.text
            gone = await request(app, "GET", url + "/download")
            assert gone.status_code == 404, gone.text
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


async def test_progress_counts_only_the_files_an_export_writes(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entity whose table is left out must not stay "to do" for ever."""
    excluded = (*service.EXCLUDED_TABLES, ("t71", "person", "test"))
    monkeypatch.setattr(service, "EXCLUDED_TABLES", excluded)
    app = app_for(seed["tenant_a"], FakeS3(), ("Tenant Admin",))
    job, _ = await _create_and_run(app, "full")
    assert job["done_entities"] == job["total_entities"]


async def test_requester_isolation(seed: dict[str, Any]) -> None:
    """One admin cannot see a colleague's exports or runs.

    The job below is already finished: a colleague's download must read
    as missing (404) without touching the file or the download counter,
    so deleting the ``requested_by`` check fails this test.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(admin, tenant_a["tenant_id"], "PRS-RI", "ri@example.com", "+31-6-873")
        fake_a = FakeS3()
        app_a = app_for(tenant_a, fake_a)
        created = await request(app_a, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app_a, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text
        key = ran.json()["manifest"]["file"]
        _, run = await _preview(app_a, {"kind": "entity", "entity": "t71.Person"})
        run_id = run["id"]
        other = await _add_user(admin, tenant_a["tenant_id"], "a-second-admin", "Tenant Admin")
        app_b = app_for(dict(other, tenant_id=tenant_a["tenant_id"]), FakeS3())
        assert (await request(app_b, "GET", "/api/v1/compliance/exports")).json() == []
        for method, path in [
            ("GET", "/api/v1/compliance/exports/" + job_id),
            ("POST", "/api/v1/compliance/exports/" + job_id + "/run"),
            ("POST", "/api/v1/compliance/exports/" + job_id + "/cancel"),
            ("DELETE", "/api/v1/compliance/exports/" + job_id),
            ("GET", "/api/v1/compliance/anonymizations/" + run_id),
            ("POST", "/api/v1/compliance/anonymizations/" + run_id + "/cancel"),
        ]:
            response = await request(app_b, method, path)
            assert response.status_code == 404, (method, path, response.text)
        assert (await request(app_b, "GET", "/api/v1/compliance/anonymizations")).json() == []
        # The finished job is the sharp case: the colleague's download
        # 404s before the claim, so the file and the counter are intact.
        denied = await request(app_b, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert denied.status_code == 404, denied.text
        assert key in fake_a.objects, "a colleague's probe must not consume the file"
        status = await request(app_a, "GET", "/api/v1/compliance/exports/" + job_id)
        assert status.json()["status"] == "done", status.text
        assert status.json()["download_count"] == 0, status.text
    finally:
        await admin.close()


async def test_atomic_one_time_download(seed: dict[str, Any]) -> None:
    """Concurrent first uses: exactly one download, the rest conflict.

    The claim is a single atomic UPDATE ... WHERE download_count <
    max_downloads RETURNING, so concurrent first uses serialize on the
    job row: one wins, every replay fails closed with 409.
    """
    import asyncio as _asyncio

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(admin, tenant_a["tenant_id"], "PRS-1T", "ot@example.com", "+31-6-874")
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(
            app, "POST", "/api/v1/compliance/exports", json={"kind": "full", "one_time_use": True}
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text

        async def _download() -> object:
            return await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")

        # Bounded: a claim/lock regression must fail, never hang the suite.
        first, second = await _asyncio.wait_for(
            _asyncio.gather(_download(), _download()), timeout=120
        )
        codes = sorted([first.status_code, second.status_code])
        assert codes == [200, 409], [first.text, second.text]
        # A losing replay only fails closed: the file stays until
        # retention, so the next replay 409s again instead of 404ing.
        replay = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert replay.status_code == 409, replay.text

        # Row level: three racing claims admit exactly one winner.
        job2 = await admin.fetchrow(
            "INSERT INTO compliance.export_job"
            " (tenant_id, kind, status, requested_by, expires_at, max_downloads,"
            "  created_at, updated_at)"
            " VALUES ($1, 'full', 'done', $2, now() + interval '1 hour', 1, now(), now())"
            " RETURNING id",
            tenant_a["tenant_id"],
            tenant_a["user_id"],
        )
        conns = [await asyncpg.connect(ADMIN_DSN) for _ in range(3)]
        try:
            from erp_compliance import tables as compliance_tables

            results = await _asyncio.wait_for(
                _asyncio.gather(
                    *(
                        compliance_tables.claim_download(
                            conn, tenant_id=tenant_a["tenant_id"], job_id=job2["id"]
                        )
                        for conn in conns
                    )
                ),
                timeout=120,
            )
        finally:
            for conn in conns:
                await conn.close()
        assert sorted(results) == [False, False, True]
        await admin.execute("DELETE FROM compliance.export_job WHERE id = $1", job2["id"])
    finally:
        await admin.close()


async def test_concurrent_burst_fails_fast(seed: dict[str, Any]) -> None:
    """A download burst never stalls the API: fast 200/409/503s.

    Twenty parallel downloads on one link: the per-process cap serves a
    few and answers 503 + Retry-After to the rest instead of queueing
    behind the engine pool, and the side channel has its own pool, so no
    request ever waits on a connection it holds. Exactly one download
    wins the one-time claim either way, and a normal request on the
    same app still succeeds afterwards.
    """
    import asyncio as _asyncio
    import time as _time

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-BURST", "burst@example.com", "+31-6-876"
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

        async def _download() -> object:
            return await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")

        started = _time.monotonic()
        results = await _asyncio.wait_for(
            _asyncio.gather(*(_download() for _ in range(20))), timeout=120
        )
        elapsed = _time.monotonic() - started
        codes = sorted(result.status_code for result in results)
        assert set(codes) <= {200, 409, 503}, codes
        assert codes.count(200) == 1, codes
        assert elapsed < 60, elapsed
        # The API still answers afterwards: no pool is wedged.
        listed = await request(app, "GET", "/api/v1/compliance/exports")
        assert listed.status_code == 200, listed.text
    finally:
        await admin.close()


async def test_heavy_routes_shed_load_with_503(seed: dict[str, Any]) -> None:
    """Beyond the per-process cap, heavy routes answer 503 + Retry-After.

    Holding every heavy-request slot and then downloading proves the
    fail-fast contract deterministically: a problem+json 503 with a
    Retry-After header, and the slot count restored afterwards.
    """
    from erp_compliance import api as compliance_api
    from erp_compliance import limits as compliance_limits

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-503", "s503@example.com", "+31-6-941"
        )
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text
        for _ in range(compliance_limits.MAX_CONCURRENT_REQUESTS):
            assert compliance_api._HEAVY_REQUESTS.acquire(blocking=False)
        try:
            # The cap is really hit: one more slot is unavailable.
            assert not compliance_api._HEAVY_REQUESTS.acquire(blocking=False)
            shed = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
            assert shed.status_code == 503, shed.text
            assert shed.headers.get("retry-after") == "5", shed.headers
            body = shed.json()
            assert body["type"] == "overloaded" and body["status"] == 503, body
            assert body.get("retry_after") == 5, body
        finally:
            for _ in range(compliance_limits.MAX_CONCURRENT_REQUESTS):
                compliance_api._HEAVY_REQUESTS.release()
        # Slots restored: the same download works immediately after.
        ok = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert ok.status_code == 200, ok.text
    finally:
        await admin.close()


async def test_export_failed_on_missing_storage(seed: dict[str, Any]) -> None:
    """Without a file backend the run fails closed on the job row."""
    from erp_core.storage import S3Settings

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(admin, tenant_a["tenant_id"], "PRS-FS", "fs@example.com", "+31-6-875")
        empty = S3Settings(endpoint_url="", access_key="", secret_key="", bucket="", region="")
        app = app_for(tenant_a, FakeS3())

        def _override_store() -> tuple[None, S3Settings]:
            return None, empty

        from erp_compliance.api import compliance_store

        app.dependency_overrides[compliance_store] = _override_store
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        # Unhandled server errors re-raise through the test transport:
        # the run still records its failure on the job row first.
        with pytest.raises(Exception, match=r"[Ss]torage"):
            await request(
                app, "POST", "/api/v1/compliance/exports/" + created.json()["id"] + "/run"
            )
        job = await request(app, "GET", "/api/v1/compliance/exports/" + created.json()["id"])
        assert job.json()["status"] == "failed", job.text
        assert "storage" in (job.json()["error"] or "").lower()
    finally:
        await admin.close()


async def test_export_without_config_as_code_skips_cleanly(seed: dict[str, Any]) -> None:
    """Without the module the export degrades with a documented reason."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(admin, tenant_a["tenant_id"], "PRS-NC", "nc@example.com", "+31-6-876")
        app = app_for(tenant_a, FakeS3())
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        ran = await request(
            app, "POST", "/api/v1/compliance/exports/" + created.json()["id"] + "/run"
        )
        assert ran.status_code == 200, ran.text
        manifest = ran.json()["manifest"]
        assert manifest["config_as_code"]["included"] is False
        assert "skipped" in manifest["config_as_code"]["reason"]
    finally:
        await admin.close()


async def test_export_with_config_as_code_embeds_config(seed: dict[str, Any]) -> None:
    """With the module enabled the export embeds the tenant configuration."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(admin, tenant_a["tenant_id"], "PRS-CC", "cc@example.com", "+31-6-877")
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'config_as_code', 'enabled')"
            " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'enabled'",
            tenant_a["tenant_id"],
        )
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        ran = await request(
            app, "POST", "/api/v1/compliance/exports/" + created.json()["id"] + "/run"
        )
        assert ran.status_code == 200, ran.text
        manifest = ran.json()["manifest"]
        assert manifest["config_as_code"]["included"] is True
        import io as _io
        import zipfile as _zipfile

        zf = _zipfile.ZipFile(_io.BytesIO(fake.objects[manifest["file"]]))
        assert "meta/config-as-code.json" in zf.namelist()
    finally:
        await admin.close()


async def test_a_failing_config_export_does_not_abort_the_export() -> None:
    """The archive is still saved when the provider's query failed (issue #418)."""

    class _FailingExport:
        async def available(self, _feature: str) -> bool:
            return True

        async def call(self, _feature: str, connection: Any, **_: Any) -> None:
            await connection.fetchval("SELECT 1 / 0")

    connection = await _admin()
    try:
        async with connection.transaction():
            engine: Any = SimpleNamespace(
                features=_FailingExport(), tx=SimpleNamespace(connection=connection)
            )
            included, _, reason = await _config_as_code_payload(engine, uuid.uuid4())
            assert not included
            assert "failed and was skipped" in reason
            assert await connection.fetchval("SELECT 1") == 1
    finally:
        await connection.close()


async def test_subject_export_skips_unreadable_links(seed: dict[str, Any]) -> None:
    """Rows the caller may not read are left out, not failed.

    Subject exports run through the caller's own read path, so a linked
    record the requester cannot read is skipped (never failed, never
    leaked). Proven here with an admin whose Note grant is revoked.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-SU", "su@example.com", "+31-6-878"
        )
        note_id = await _insert_note(admin, tenant_a["tenant_id"], person_id, "linked note")
        # meta.permission is module-scoped; the fixture re-seeds it per
        # test, so revoking here cannot leak into other tests.
        await admin.execute(
            "DELETE FROM meta.permission WHERE entity_key = 't71.Note' AND role = 'Tenant Admin'"
        )
        app = app_for(tenant_a, FakeS3())
        created = await request(
            app,
            "POST",
            "/api/v1/compliance/exports",
            json={"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)},
        )
        assert created.status_code == 201, created.text
        ran = await request(
            app, "POST", "/api/v1/compliance/exports/" + created.json()["id"] + "/run"
        )
        assert ran.status_code == 200, ran.text
        assert ran.json()["status"] == "done", ran.json()
        downloaded = await request(
            app, "GET", "/api/v1/compliance/exports/" + created.json()["id"] + "/download"
        )
        assert downloaded.status_code == 200, downloaded.text
        payload = json.loads(downloaded.content.decode())
        assert payload["document"]["id"] == str(person_id)
        assert payload.get("linked", {}) == {}
        assert str(note_id) not in downloaded.text
    finally:
        await admin.close()


async def test_subject_export_leaves_out_rows_of_a_hidden_table(seed: dict[str, Any]) -> None:
    """A table field above the caller's permission level hides its rows (issue #415)."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-HT", "ht@example.com", "+31-6-880"
        )
        await _insert_line(admin, tenant_a["tenant_id"], person_id, "line H", "111-22-3333")
        await admin.execute(
            "UPDATE meta.field SET permlevel = 5"
            " WHERE entity_key = 't71.Person' AND fieldtype = 'table'"
        )
        invalidate_all_cached()
        app = app_for(tenant_a, FakeS3())
        base = "/api/v1/compliance/exports"
        created = await request(
            app,
            "POST",
            base,
            json={"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)},
        )
        assert created.status_code == 201, created.text
        export = base + "/" + created.json()["id"]
        ran = await request(app, "POST", export + "/run")
        assert ran.status_code == 200, ran.text
        downloaded = await request(app, "GET", export + "/download")
        assert downloaded.status_code == 200, downloaded.text
        assert json.loads(downloaded.content.decode())["children"] == {}
        assert "111-22-3333" not in downloaded.text
    finally:
        await admin.close()


async def test_memory_bound_streaming_and_caps(seed: dict[str, Any]) -> None:
    """Blobs above the stream chunk stream through; caps refuse oversized work."""
    import erp_compliance.limits as compliance_limits

    admin = await _admin()
    real_max = compliance_limits.MAX_ATTACHMENT_BYTES
    real_subject = compliance_limits.SUBJECT_INLINE_MAX_BYTES
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-MB", "mb@example.com", "+31-6-879"
        )
        fake = FakeS3()
        big = b"x" * (3 * 65536 + 123)
        key = storage_key_for(tenant_a["tenant_id"], "t71.Person", person_id, "big.bin")
        fake.objects[key] = big
        await admin.execute(
            "INSERT INTO core.attachment"
            " (id, tenant_id, parent_entity, parent_id, storage_key, filename,"
            "  content_type, size_bytes, status, attached_at)"
            " VALUES ($1, $2, 't71.Person', $3, $4, 'big.bin',"
            "  'application/octet-stream', $5, 'attached', now())",
            uuid.uuid4(),
            tenant_a["tenant_id"],
            person_id,
            key,
            len(big),
        )
        # The cap admits the blob (it proves chunked streaming by exceeding
        # the 64 KiB stream chunk); the refusal cases below lower it.
        compliance_limits.MAX_ATTACHMENT_BYTES = len(big) + 1
        app = app_for(tenant_a, fake)
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        ran = await request(
            app, "POST", "/api/v1/compliance/exports/" + created.json()["id"] + "/run"
        )
        assert ran.status_code == 200, ran.text
        manifest = ran.json()["manifest"]
        assert manifest["entities"]["core.attachment"]["blob_bytes"] == len(big)
        import hashlib as _hashlib
        import io as _io
        import zipfile as _zipfile

        zf = _zipfile.ZipFile(_io.BytesIO(fake.objects[manifest["file"]]))
        names = [name for name in zf.namelist() if name.endswith("big.bin")]
        assert len(names) == 1
        assert zf.read(names[0]) == big
        assert (
            _hashlib.sha256(big).hexdigest()
            == manifest["entities"]["core.attachment"]["blob_sha256"][
                next(iter(manifest["entities"]["core.attachment"]["blob_sha256"]))
            ]
        )
        # A cap below the blob refuses it by policy instead of streaming.
        compliance_limits.MAX_ATTACHMENT_BYTES = 100
        created2 = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        ran2 = await request(
            app, "POST", "/api/v1/compliance/exports/" + created2.json()["id"] + "/run"
        )
        assert ran2.status_code == 200, ran2.text
        assert ran2.json()["manifest"]["attachments_skipped"] != []
        # The subject cap aborts oversized histories before storing them.
        compliance_limits.SUBJECT_INLINE_MAX_BYTES = 100
        created3 = await request(
            app,
            "POST",
            "/api/v1/compliance/exports",
            json={"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)},
        )
        ran3 = await request(
            app, "POST", "/api/v1/compliance/exports/" + created3.json()["id"] + "/run"
        )
        assert ran3.status_code == 400, ran3.text
    finally:
        compliance_limits.MAX_ATTACHMENT_BYTES = real_max
        compliance_limits.SUBJECT_INLINE_MAX_BYTES = real_subject
        await admin.close()


async def test_completeness_pins(seed: dict[str, Any]) -> None:
    """Extra tables ride along; exclusions are pinned in the manifest."""
    from erp_compliance.service import EXCLUDED_TABLES

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(admin, tenant_a["tenant_id"], "PRS-CP", "cp@example.com", "+31-6-880")
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'ExtraRole')",
            uuid.uuid4(),
            tenant_a["tenant_id"],
        )
        app = app_for(tenant_a, FakeS3())
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        ran = await request(
            app, "POST", "/api/v1/compliance/exports/" + created.json()["id"] + "/run"
        )
        assert ran.status_code == 200, ran.text
        manifest = ran.json()["manifest"]
        row_counts = manifest["row_counts"]
        for key in (
            "meta.customization",
            "meta.deleted_custom_field",
            "meta.tenant_module",
            "core.role",
            "core.user_role",
            "core.tenant_member",
            "core.naming_counter",
            "core.tenant",
            "core.user",
        ):
            assert key in row_counts, key
        assert row_counts["core.role"]["rows"] >= 1
        assert {entry["table"] for entry in manifest["excluded"]} == {
            schema + "." + table for schema, table, _ in EXCLUDED_TABLES
        }
    finally:
        await admin.close()


async def test_excluded_tables_leave_no_bytes(seed: dict[str, Any]) -> None:
    """Excluded tables never reach the archive, not even as bytes.

    A webhook subscription carrying a token in ``target_url`` and a
    secret in ``custom`` is in scope (its module is enabled), yet the
    export must contain neither its file nor its secrets anywhere: the
    test scans the whole archive, not just the manifest strings.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _enable(admin, tenant_a["tenant_id"], "webhooks")
        token = "tok-SECRET-" + uuid.uuid4().hex
        secret = "shh-SECRET-" + uuid.uuid4().hex
        await admin.execute(
            "INSERT INTO webhooks.webhook_subscription"
            " (id, tenant_id, name, title, target_url, event_types, active, custom)"
            " VALUES ($1, $2, 'WH-SECRET', 'secret sub', $3, $4::text[], true, $5::jsonb)",
            uuid.uuid4(),
            tenant_a["tenant_id"],
            "https://hooks.example/x?token=" + token,
            ["a"],
            json.dumps({"signing_secret": secret}),
        )
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        ran = await request(
            app, "POST", "/api/v1/compliance/exports/" + created.json()["id"] + "/run"
        )
        assert ran.status_code == 200, ran.text
        manifest = ran.json()["manifest"]
        assert "webhooks.WebhookSubscription" not in manifest["row_counts"]
        zf = zipfile.ZipFile(io.BytesIO(fake.objects[manifest["file"]]))
        names = zf.namelist()
        assert not [name for name in names if "webhook_subscription" in name], names
        for name in names:
            blob = zf.read(name)
            assert token.encode() not in blob, name
            assert secret.encode() not in blob, name
        assert "webhooks.webhook_subscription" in {entry["table"] for entry in manifest["excluded"]}
    finally:
        await admin.close()


async def test_metadata_api_serves_personal_data(seed: dict[str, Any]) -> None:
    """GET entity metadata exposes the flag the wizard and jobs read."""
    tenant_a = seed["tenant_a"]
    app = app_for(tenant_a, FakeS3())
    response = await request(app, "GET", "/api/v1/meta/t71.Person")
    assert response.status_code == 200, response.text
    fields = {item["name"]: item for item in response.json()["fields"]}
    assert fields["email"]["personal_data"] is True
    assert fields["phone"]["personal_data"] is True
    assert fields["full_name"]["personal_data"] is False


async def test_non_admin_forbidden_everywhere(seed: dict[str, Any]) -> None:
    """Without Tenant Admin all thirteen compliance routes are forbidden."""
    fake = FakeS3()
    app = app_for(seed["tenant_a"], fake, roles=("Visitor",))
    probe_id = str(uuid.uuid4())
    checks = [
        ("GET", "/api/v1/compliance/exports"),
        ("POST", "/api/v1/compliance/exports"),
        ("GET", "/api/v1/compliance/exports/" + probe_id),
        ("POST", "/api/v1/compliance/exports/" + probe_id + "/run"),
        ("POST", "/api/v1/compliance/exports/" + probe_id + "/cancel"),
        ("GET", "/api/v1/compliance/exports/" + probe_id + "/download"),
        ("DELETE", "/api/v1/compliance/exports/" + probe_id),
        ("POST", "/api/v1/compliance/anonymizations/preview"),
        ("POST", "/api/v1/compliance/anonymizations/execute"),
        ("GET", "/api/v1/compliance/anonymizations"),
        ("GET", "/api/v1/compliance/anonymizations/" + probe_id),
        ("POST", "/api/v1/compliance/anonymizations/" + probe_id + "/cancel"),
        ("GET", "/api/v1/compliance/anonymizations/log/entries"),
    ]
    bodies: dict[str, dict[str, object]] = {
        "/api/v1/compliance/exports": {"kind": "full"},
        "/api/v1/compliance/anonymizations/preview": {"kind": "entity", "entity": "t71.Person"},
        "/api/v1/compliance/anonymizations/execute": {
            "run_id": probe_id,
            "confirmation": "ANONYMIZE 1 ROW",
            "scope": {"kind": "entity", "entity": "t71.Person"},
        },
    }
    for method, path in checks:
        response = await request(app, method, path, json=bodies.get(path))
        assert response.status_code == 403, (method, path, response.text)


async def test_delete_export_and_lists(seed: dict[str, Any]) -> None:
    """Delete removes the file; lists show runs and the audit log."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-DL", "dl@example.com", "+31-6-881"
        )
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text
        key = ran.json()["manifest"]["file"]
        assert key in fake.objects
        listed = await request(app, "GET", "/api/v1/compliance/exports")
        assert [job["id"] for job in listed.json()] == [job_id]
        deleted = await request(app, "DELETE", "/api/v1/compliance/exports/" + job_id)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["status"] == "expired"
        assert key not in fake.objects
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        runs = await request(app, "GET", "/api/v1/compliance/anonymizations")
        assert [item["id"] for item in runs.json()] == [run["id"]]
        one = await request(app, "GET", "/api/v1/compliance/anonymizations/" + run["id"])
        assert one.json()["status"] == "done"
        log = await request(app, "GET", "/api/v1/compliance/anonymizations/log/entries")
        assert len(log.json()) == 1
        assert log.json()[0]["entity_key"] == "t71.Person"
    finally:
        await admin.close()


async def test_delete_running_export_is_rejected(seed: dict[str, Any]) -> None:
    """Deleting a running export 409s: its finish would revive the row.

    A delete that slipped through would mark the job expired, then the
    in-flight finish would flip it back to done with the file -- the
    audit trail would lie. Cancel first, then delete the finished file.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        fake = FakeS3()
        app = app_for(tenant_a, fake)
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        await admin.execute(
            "UPDATE compliance.export_job SET status = 'running' WHERE id = $1", UUID(job_id)
        )
        refused = await request(app, "DELETE", "/api/v1/compliance/exports/" + job_id)
        assert refused.status_code == 409, refused.text
        await admin.execute(
            "UPDATE compliance.export_job SET status = 'done' WHERE id = $1", UUID(job_id)
        )
        deleted = await request(app, "DELETE", "/api/v1/compliance/exports/" + job_id)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["status"] == "expired"
    finally:
        await admin.close()


async def test_delete_reports_unreachable_storage_as_502(seed: dict[str, Any]) -> None:
    """A failed S3 delete is a 502 with the message; the key stays.

    The file is still there and the job must not pretend otherwise:
    the key survives so the retention job retries the delete.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-502", "s502@example.com", "+31-6-940"
        )

        class _FailingDelete(FakeS3):
            def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
                raise RuntimeError("boom: storage unreachable")

        fake = _FailingDelete()
        app = app_for(tenant_a, fake)
        created = await request(app, "POST", "/api/v1/compliance/exports", json={"kind": "full"})
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        ran = await request(app, "POST", "/api/v1/compliance/exports/" + job_id + "/run")
        assert ran.status_code == 200, ran.text
        key = ran.json()["manifest"]["file"]
        assert key in fake.objects
        failed = await request(app, "DELETE", "/api/v1/compliance/exports/" + job_id)
        assert failed.status_code == 502, failed.text
        assert "boom" in failed.text
        assert key in fake.objects
        status = await request(app, "GET", "/api/v1/compliance/exports/" + job_id)
        assert status.json()["status"] == "done", status.text
    finally:
        await admin.close()


async def test_one_time_download_refuses_replays(seed: dict[str, Any]) -> None:
    """The second use of a one-time link 409s but the file stays.

    Only retention (or an explicit delete) removes the winner's file:
    a sequential double-click must not kill the minted URL, so the
    object is still there, the bytes are intact, the job stays done
    with a single counted download, and replays keep 409ing.
    """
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
        assert key in fake.objects, "a losing replay must not delete the winner's file"
        assert fake.objects[key].startswith(b"PK"), "the minted URL still serves the ZIP"
        status = await request(app, "GET", "/api/v1/compliance/exports/" + job_id)
        assert status.json()["status"] == "done", status.text
        assert status.json()["download_count"] == 1, status.text
        third = await request(app, "GET", "/api/v1/compliance/exports/" + job_id + "/download")
        assert third.status_code == 409, third.text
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


async def test_subject_export_lists_values_of_deleted_custom_fields(seed: dict[str, Any]) -> None:
    """No document shows them, but they are still held (issue #482)."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        tenant_id = tenant_a["tenant_id"]
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, 't71.Person', 'custom_field',"
            ' \'{"name": "hobby", "type": "data", "label": "Hobby"}\')',
            tenant_id,
        )
        person_id = await _insert_person(admin, tenant_id, "PRS-GONE", "g@example.com", "+31-6-1")
        stranger_id = await _insert_person(admin, tenant_id, "PRS-ELSE", "e@example.com", "+31-6-2")
        line_id = await _insert_line(admin, tenant_id, person_id, "line G", "111")
        note_id = await _insert_note(admin, tenant_id, person_id, "linked")
        for table, row_id in (
            ("person", person_id),
            ("person", stranger_id),
            ("line", line_id),
            ("note", note_id),
        ):
            await admin.execute(
                f"UPDATE t71.{table} SET custom = $2 WHERE id = $1",
                row_id,
                json.dumps(
                    {"grade": table, "hobby": "chess", "zero": 0, "no": False, "empty": None}
                ),
            )
        app = app_for(tenant_a, FakeS3())
        created = await request(
            app,
            "POST",
            "/api/v1/compliance/exports",
            json={"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)},
        )
        job = "/api/v1/compliance/exports/" + created.json()["id"]
        ran = await request(app, "POST", job + "/run")
        assert ran.status_code == 200, ran.text
        payload = json.loads((await request(app, "GET", job + "/download")).content)
        assert payload["document"]["hobby"] == "chess"
        assert payload["deleted_fields"] == {
            "t71.Person": {str(person_id): {"grade": "person", "zero": 0, "no": False}},
            # These two have no field "hobby".
            "t71.Line": {str(line_id): {"grade": "line", "hobby": "chess", "zero": 0, "no": False}},
            "t71.Note": {str(note_id): {"grade": "note", "hobby": "chess", "zero": 0, "no": False}},
        }
    finally:
        await admin.close()
