"""Personal data anonymization tests (issue #71, section 19).

Placeholder unit tests are pure; the database tests prove the whole
contract: dry-run previews change nothing, execute irreversibly replaces
every personal value in scope (including on submitted documents, through
the ONLY trigger exception), non-personal columns stay immutable, audit
diffs are scrubbed so the original is unrecoverable, every run is audited
in the append-only log, and stale previews or wrong confirmations fail
closed.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from conftest import ADMIN_DSN, FakeS3, app_for, request, storage_key_for
from erp_compliance.anonymize import placeholder_for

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
    status: str = "Active",
    submitted: bool = False,
) -> UUID:
    doc_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO t71.person (id, tenant_id, name, full_name, email, phone, status)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7)",
        doc_id,
        tenant_id,
        name,
        name,
        email,
        phone,
        status,
    )
    if submitted:
        await admin.execute("UPDATE t71.person SET docstatus = 1 WHERE id = $1", doc_id)
    return doc_id


async def _insert_note(admin: asyncpg.Connection, tenant_id: UUID, person_id: UUID) -> UUID:
    doc_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO t71.note (id, tenant_id, name, body, person)"
        " VALUES ($1, $2, $3, 'call back soon', $4)",
        doc_id,
        tenant_id,
        "NOTE-" + doc_id.hex[:8],
        person_id,
    )
    return doc_id


async def _insert_line(
    admin: asyncpg.Connection, tenant_id: UUID, person_id: UUID, ssn: str
) -> UUID:
    doc_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO t71.line (id, tenant_id, parent_id, parent_field, idx, label, ssn)"
        " VALUES ($1, $2, $3, 'lines', 0, 'line', $4)",
        doc_id,
        tenant_id,
        person_id,
        ssn,
    )
    return doc_id


async def _person(admin: asyncpg.Connection, doc_id: UUID) -> dict[str, Any]:
    row = await admin.fetchrow("SELECT * FROM t71.person WHERE id = $1", doc_id)
    assert row is not None
    return dict(row)


async def _audit_texts(admin: asyncpg.Connection, doc_id: UUID) -> list[str]:
    rows = await admin.fetch("SELECT diff FROM audit.change_log WHERE document_id = $1", doc_id)
    out = []
    for row in rows:
        out.append(row["diff"] if isinstance(row["diff"], str) else json.dumps(row["diff"]))
    return out


async def _preview(
    app: Any, scope: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    response = await request(app, "POST", "/api/v1/compliance/anonymizations/preview", json=scope)
    assert response.status_code == 201, response.text
    return response.status_code, response.json()


async def _execute(app: Any, run_id: str, confirmation: str) -> Any:
    return await request(
        app,
        "POST",
        "/api/v1/compliance/anonymizations/execute",
        json={"run_id": run_id, "confirmation": confirmation},
    )


def test_placeholders_are_type_aware_and_non_reversible() -> None:
    """Fixed markers per type, never a hash of the original value."""
    assert placeholder_for("data", nullable=True, options=None) == ("[redacted]", False)
    assert placeholder_for("text", nullable=False, options=None) == ("[redacted]", False)
    assert placeholder_for("int", nullable=True, options=None) == (0, False)
    assert placeholder_for("decimal", nullable=False, options=None) == (0, False)
    assert placeholder_for("check", nullable=True, options=None) == (False, False)
    assert placeholder_for("date", nullable=True, options=None) == (date(1970, 1, 1), False)
    assert placeholder_for("select", nullable=True, options=None) == (None, False)
    assert placeholder_for("select", nullable=False, options={"choices": ["New", "Active"]}) == (
        "New",
        False,
    )
    assert placeholder_for("multi_select", nullable=False, options=None) == ([], False)
    assert placeholder_for("link", nullable=True, options=None) == (None, False)
    # A non-nullable relation cannot be redacted without breaking the
    # reference: the run reports it as skipped instead.
    assert placeholder_for("link", nullable=False, options=None) == (None, True)
    assert placeholder_for("json", nullable=True, options=None) == (None, False)
    assert placeholder_for("table", nullable=True, options=None) == (None, True)
    assert placeholder_for("nope", nullable=True, options=None) == (None, True)


async def test_preview_changes_nothing(seed: dict[str, Any]) -> None:
    """Dry-run: counts per entity and field, zero writes."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-P1", "preview@example.com", "+31-6-700"
        )
        # The child row joins while the parent is still a draft, then submits.
        await _insert_line(admin, tenant_a["tenant_id"], person_id, "999-11-2222")
        await admin.execute("UPDATE t71.person SET docstatus = 1 WHERE id = $1", person_id)
        before = await _person(admin, person_id)
        audit_before = await admin.fetchval(
            "SELECT count(*) FROM audit.change_log WHERE document_id = $1", person_id
        )
        app = app_for(tenant_a, FakeS3())
        status, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        assert status == 201
        assert run["status"] == "preview"
        preview = run["preview"]
        assert preview["total_rows"] == 1
        assert preview["entities"]["t71.Person"]["rows"] == 1
        assert preview["entities"]["t71.Person"]["fields"] == {"email": 1, "phone": 1}
        assert run["confirmation"] == "ANONYMIZE 1 ROW"
        assert run["preview_hash"]
        # Nothing changed: no row writes, no audit rows, no log rows.
        assert await _person(admin, person_id) == before
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM audit.change_log WHERE document_id = $1", person_id
            )
            == audit_before
        )
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM compliance.anonymization_log WHERE tenant_id = $1",
                tenant_a["tenant_id"],
            )
            == 0
        )
    finally:
        await admin.close()


async def test_execute_replaces_and_scrubs_irreversibly(seed: dict[str, Any]) -> None:
    """Submitted documents are anonymized; the original is unrecoverable."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        email = "irreversible@example.com"
        phone = "+31-6-12345678"
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-X1", email, phone, submitted=True
        )
        assert (await _person(admin, person_id))["docstatus"] == 1
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        result = executed.json()
        assert result["status"] == "done", result
        assert result["result"]["total_rows"] == 1
        # The row carries placeholders; everything else is untouched.
        after = await _person(admin, person_id)
        assert after["email"] == "[redacted]"
        assert after["phone"] == "[redacted]"
        assert after["full_name"] == "PRS-X1"
        assert after["status"] == "Active"
        assert after["docstatus"] == 1
        assert int(after["version"]) >= 2
        # The original value is gone from the row, the audit diffs and the
        # version history (which reads from the audit trail).
        for text in await _audit_texts(admin, person_id):
            assert email not in text and phone not in text
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM t71.person WHERE tenant_id = $1"
                " AND (email = $2 OR phone = $3)",
                tenant_a["tenant_id"],
                email,
                phone,
            )
            == 0
        )
        # Audited with field names but never values.
        log = await admin.fetchrow(
            "SELECT entity_key, document_id, rows_affected, fields, scope"
            " FROM compliance.anonymization_log WHERE run_id = $1",
            UUID(run["id"]),
        )
        assert log is not None
        assert log["entity_key"] == "t71.Person"
        assert log["document_id"] == person_id
        assert log["rows_affected"] == 1
        assert set(log["fields"]) == {"email", "phone"}
        assert email not in json.dumps(
            {"entity": log["entity_key"], "fields": sorted(log["fields"])}
        )
    finally:
        await admin.close()


async def test_entity_scope_counts_and_non_personal_stays(seed: dict[str, Any]) -> None:
    """A filtered set of one entity: counts match, ledger-like columns stay."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        tenant_b = seed["tenant_b"]
        for index in range(3):
            await _insert_person(
                admin,
                tenant_a["tenant_id"],
                "PRS-E" + str(index),
                "entity" + str(index) + "@example.com",
                "+31-6-800" + str(index),
            )
        await _insert_person(
            admin, tenant_b["tenant_id"], "PRS-EB", "other-tenant@example.com", "+31-6-900"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
        assert run["preview"]["total_rows"] == 3
        assert run["preview"]["entities"]["t71.Person"]["fields"]["email"] == 3
        assert run["confirmation"] == "ANONYMIZE 3 ROWS"
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        assert executed.json()["result"]["total_rows"] == 3
        remaining = await admin.fetchval(
            "SELECT count(*) FROM t71.person WHERE tenant_id = $1 AND email <> '[redacted]'",
            tenant_a["tenant_id"],
        )
        assert remaining == 0
        # The other tenant's rows are untouched.
        assert (
            await admin.fetchval(
                "SELECT email FROM t71.person WHERE tenant_id = $1",
                tenant_b["tenant_id"],
            )
            == "other-tenant@example.com"
        )
    finally:
        await admin.close()


async def test_subject_scope_covers_graph(seed: dict[str, Any]) -> None:
    """Subject: the document, its child rows and the rows that link to it."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-S1", "subject@example.com", "+31-6-710"
        )
        line_id = await _insert_line(admin, tenant_a["tenant_id"], person_id, "111-22-3333")
        note_id = await _insert_note(admin, tenant_a["tenant_id"], person_id)
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)}
        )
        assert run["preview"]["total_rows"] == 3
        assert set(run["preview"]["entities"]) == {"t71.Person", "t71.Line", "t71.Note"}
        assert run["confirmation"] == "ANONYMIZE 3 ROWS"
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        assert (await _person(admin, person_id))["email"] == "[redacted]"
        assert (await admin.fetchrow("SELECT ssn FROM t71.line WHERE id = $1", line_id))["ssn"] == (
            "[redacted]"
        )
        # The note has no personal fields: untouched, link intact.
        note = await admin.fetchrow("SELECT body, person FROM t71.note WHERE id = $1", note_id)
        assert note["body"] == "call back soon" and note["person"] == person_id
    finally:
        await admin.close()


async def test_stale_preview_fails_closed(seed: dict[str, Any]) -> None:
    """Data created after the preview aborts the execute with 409."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-STALE", "stale@example.com", "+31-6-720"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-STALE2", "stale2@example.com", "+31-6-721"
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 409, executed.text
        status = await request(app, "GET", "/api/v1/compliance/anonymizations/" + run["id"])
        assert status.json()["status"] == "failed"
        # Nothing was anonymized.
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM t71.person WHERE tenant_id = $1 AND email <> '[redacted]'",
                tenant_a["tenant_id"],
            )
            == 2
        )
    finally:
        await admin.close()


async def test_wrong_confirmation_fails_without_writing(seed: dict[str, Any]) -> None:
    """The typed phrase must match exactly; a miss is a 400 with no writes."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-CF", "confirm@example.com", "+31-6-730"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        assert run["confirmation"] == "ANONYMIZE 1 ROW"
        executed = await _execute(app, run["id"], "anonymize 1 row")
        assert executed.status_code == 400, executed.text
        assert (await _person(admin, person_id))["email"] == "confirm@example.com"
    finally:
        await admin.close()


async def test_attachments_deleted_only_on_request(seed: dict[str, Any]) -> None:
    """Attachment blobs die only when the scope explicitly asks."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-AT", "attach@example.com", "+31-6-740"
        )
        fake = FakeS3()
        key = storage_key_for(tenant_a["tenant_id"], "t71.Person", person_id, "photo.png")
        fake.objects[key] = b"png-bytes"
        attachment_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO core.attachment"
            " (id, tenant_id, parent_entity, parent_id, storage_key, filename,"
            "  content_type, size_bytes, status, attached_at)"
            " VALUES ($1, $2, 't71.Person', $3, $4, 'photo.png', 'image/png', 9,"
            "  'attached', now())",
            attachment_id,
            tenant_a["tenant_id"],
            person_id,
            key,
        )
        app = app_for(tenant_a, fake)
        _, run = await _preview(
            app,
            {
                "kind": "document",
                "entity": "t71.Person",
                "document_id": str(person_id),
            },
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        # Not requested: the blob survives.
        assert key in fake.objects
        assert (
            await admin.fetchval(
                "SELECT status FROM core.attachment WHERE id = $1", attachment_id
            )
            == "attached"
        )
        _, run2 = await _preview(
            app,
            {
                "kind": "document",
                "entity": "t71.Person",
                "document_id": str(person_id),
                "include_attachments": True,
            },
        )
        executed2 = await _execute(app, run2["id"], run2["confirmation"])
        assert executed2.status_code == 200, executed2.text
        assert executed2.json()["result"]["attachments_deleted"] == 1
        assert key not in fake.objects
        assert (
            await admin.fetchval(
                "SELECT status FROM core.attachment WHERE id = $1", attachment_id
            )
            == "deleted"
        )
    finally:
        await admin.close()


async def test_anonymization_log_is_append_only(seed: dict[str, Any]) -> None:
    """The audit trail cannot be rewritten, even by a superuser session."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-LG", "log@example.com", "+31-6-750"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        with pytest.raises(asyncpg.exceptions.PostgresError):
            await admin.execute(
                "UPDATE compliance.anonymization_log SET rows_affected = 0 WHERE run_id = $1",
                UUID(run["id"]),
            )
        with pytest.raises(asyncpg.exceptions.PostgresError):
            await admin.execute(
                "DELETE FROM compliance.anonymization_log WHERE run_id = $1", UUID(run["id"])
            )
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM compliance.anonymization_log WHERE run_id = $1",
                UUID(run["id"]),
            )
            == 1
        )
    finally:
        await admin.close()
