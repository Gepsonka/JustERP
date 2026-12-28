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

import asyncio
import json
import os
import uuid
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from compliance_testkit import ADMIN_DSN, FakeS3, _enable, app_for, request, storage_key_for
from erp_compliance import jobs as compliance_jobs
from erp_compliance import tables as compliance_tables
from erp_compliance.anonymize import placeholder_for
from erp_compliance.tables import ANONYMIZATION_LOG, ANONYMIZATION_RUN
from erp_core import errors, sdk
from erp_core.modules.features import FeaturesView, invalidate_feature_cache
from erp_core.sdk import TenantConnection, audit_scrub, delete_where, insert, update, update_where
from erp_core.tables import CHANGE_LOG
from erp_core.testing.locks import hold_rows

pytestmark = pytest.mark.db

#: The scratch person table as a plain data-layer writer sees it.
_PERSON_TABLE = sdk.Table("t71.person", columns=("email",), register=False)


ENGINE_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp"
)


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


def test_placeholders_are_type_aware_and_non_reversible() -> None:
    """Fixed markers per type, never a hash of the original value."""
    # Nullable always wins over unique (NULLs never collide, not even
    # under a unique index); non-nullable unique fields get distinct
    # random markers per row.
    assert placeholder_for("data", nullable=True, unique=False, options=None) == (None, False)
    assert placeholder_for("text", nullable=False, unique=False, options=None) == (
        "[redacted]",
        False,
    )
    assert placeholder_for("int", nullable=True, unique=False, options=None) == (None, False)
    assert placeholder_for("decimal", nullable=False, unique=False, options=None) == (0, False)
    assert placeholder_for("check", nullable=True, unique=False, options=None) == (None, False)
    assert placeholder_for("date", nullable=True, unique=False, options=None) == (None, False)
    assert placeholder_for("select", nullable=True, unique=False, options=None) == (None, False)
    assert placeholder_for(
        "select", nullable=False, unique=False, options={"choices": ["New", "Active"]}
    ) == ("New", False)
    assert placeholder_for("multi_select", nullable=False, unique=False, options=None) == (
        [],
        False,
    )
    assert placeholder_for("link", nullable=True, unique=False, options=None) == (None, False)
    # A non-nullable relation cannot be redacted without breaking the
    # reference: the run reports it as skipped instead.
    assert placeholder_for("link", nullable=False, unique=False, options=None) == (None, True)
    assert placeholder_for("json", nullable=True, unique=False, options=None) == (None, False)
    assert placeholder_for("table", nullable=True, unique=False, options=None) == (None, True)
    assert placeholder_for("nope", nullable=True, unique=False, options=None) == (None, False)
    # Nullable always wins over unique (NULLs never collide, not even
    # under a unique index); required unique fields get distinct random
    # markers per row instead of one shared fixed marker.
    assert placeholder_for("data", nullable=True, unique=True, options=None) == (None, False)
    first = placeholder_for("data", nullable=False, unique=True, options=None, row_key="row-1")
    second = placeholder_for("data", nullable=False, unique=True, options=None, row_key="row-2")
    assert first[0] != second[0]
    assert first[1] is False
    assert second[1] is False
    # Same row id reproduces the same marker (the audit scrub relies on it).
    repeat = placeholder_for("data", nullable=False, unique=True, options=None, row_key="row-1")
    assert repeat == first
    # The marker never derives from the original value: brute-forcing a
    # low-entropy original back from its marker must be impossible.
    import hashlib as _hashlib

    original = "secret@example.com"
    marker, skipped = placeholder_for(
        "data", nullable=False, unique=True, options=None, row_key="row-9"
    )
    assert skipped is False
    assert isinstance(marker, str)
    assert original not in marker
    assert marker not in _hashlib.sha256(original.encode()).hexdigest()
    # Unique int markers fit int4 columns.
    int_marker, _ = placeholder_for(
        "int", nullable=False, unique=True, options=None, row_key="row-9"
    )
    assert isinstance(int_marker, int)
    assert int_marker < 2_000_000_000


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
        assert preview["total_rows"] == 2
        assert preview["entities"]["t71.Person"]["rows"] == 1
        assert preview["entities"]["t71.Line"]["fields"] == {"ssn": 1}
        assert preview["entities"]["t71.Person"]["fields"] == {"email": 1, "phone": 1}
        assert run["confirmation"] == "ANONYMIZE 2 ROWS"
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
        # Nullable personal columns become NULL (never collide, not even
        # under a unique index); everything else is untouched.
        after = await _person(admin, person_id)
        assert after["email"] is None
        assert after["phone"] is None
        assert after["full_name"] == "PRS-X1"
        assert after["status"] == "Active"
        assert after["docstatus"] == 1
        assert int(after["version"]) >= 2
        # The original value is gone from the row, the audit diffs and the
        # version history (which reads from the audit trail).
        for text in await _audit_texts(admin, person_id):
            assert email not in text
            assert phone not in text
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
        # The audit trail carries names, never values: prove it on the
        # stored rows, not on a dict the test builds itself.
        stored_run = await admin.fetchrow(
            "SELECT scope, preview FROM compliance.anonymization_run WHERE id = $1",
            UUID(run["id"]),
        )
        assert email not in json.dumps(dict(stored_run))
        assert phone not in json.dumps(dict(stored_run))
        stored_logs = await admin.fetch(
            "SELECT scope, fields FROM compliance.anonymization_log WHERE run_id = $1",
            UUID(run["id"]),
        )
        assert stored_logs, "every execution appends audit rows"
        for entry in stored_logs:
            assert email not in json.dumps(dict(entry))
            assert phone not in json.dumps(dict(entry))
    finally:
        await admin.close()


async def test_personals_builder_covers_columns_and_custom(seed: dict[str, Any]) -> None:
    """The personals builder maps personal columns AND custom keys.

    Regression: the builder once called the placeholder with a wrong
    keyword and built the spec objects with wrong fields, which raised
    TypeError on any preview touching personal data. The end-to-end run
    below executes the builder for both a personal column (email) and a
    personal custom key (nickname).
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await admin.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label,"
            " storage, options, required, personal_data, in_list_view, in_filter)"
            " VALUES ('t71.Person', 'nickname', 't71', 'data', 'Nickname',"
            " 'custom', NULL, FALSE, TRUE, FALSE, FALSE),"
            " ('t71.Person', 'other', 't71', 'data', 'Other',"
            " 'custom', NULL, FALSE, FALSE, FALSE, FALSE)"
        )
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-C1", "custom@example.com", "+31-6-111"
        )
        await admin.execute(
            "UPDATE t71.person SET custom = $2::jsonb WHERE id = $1",
            person_id,
            json.dumps({"nickname": "Bobby", "other": "keep"}),
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
        entity_preview = run["preview"]["entities"]["t71.Person"]
        assert "email" in entity_preview["personal_fields"]
        assert "nickname" in entity_preview["personal_fields"]
        stored = await admin.fetchrow(
            "SELECT scope, preview FROM compliance.anonymization_run WHERE id = $1",
            UUID(run["id"]),
        )
        assert "Bobby" not in json.dumps(dict(stored))
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        after = await _person(admin, person_id)
        assert after["email"] is None
        custom = after["custom"]
        if isinstance(custom, str):
            custom = json.loads(custom)
        assert custom["nickname"] is None
        assert custom["other"] == "keep"
    finally:
        await admin.close()


async def test_scrub_clears_history_of_previously_cleared_rows(seed: dict[str, Any]) -> None:
    """Audit history is scrubbed even when the row needs no rewrite.

    A document whose personal fields were cleared before the run (and a
    row that never held any) keeps its originals in ``audit.change_log``
    -- the insert diff and the ``{old: ...}`` update diff. Execute must
    scrub every personal field of every in-scope document, rewritten or
    not, so no original survives anywhere.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        email, phone = "cy@example.com", "+363333"
        cleared_id = await _insert_person(admin, tenant_a["tenant_id"], "PRS-CLEARED", email, phone)
        await admin.execute(
            "UPDATE t71.person SET email = NULL, phone = NULL WHERE id = $1", cleared_id
        )
        never_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO t71.person (id, tenant_id, name, full_name, status)"
            " VALUES ($1, $2, 'PRS-NEVER', 'PRS-NEVER', 'Active')",
            never_id,
            tenant_a["tenant_id"],
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        assert executed.json()["status"] == "done", executed.text
        for text in await _audit_texts(admin, cleared_id):
            assert email not in text and phone not in text, text
        for text in await _audit_texts(admin, never_id):
            assert email not in text and phone not in text, text
        # The cleared row still reads cleared; the never-held row is intact.
        assert (await _person(admin, cleared_id))["email"] is None
        assert (await _person(admin, never_id))["email"] is None
    finally:
        await admin.close()


async def test_tenant_b_document_executes_in_isolation(seed: dict[str, Any]) -> None:
    """Tenant B's real document anonymizes without touching tenant A.

    The pgTAP tenant-B check pins the trigger window; this pins the
    whole path with real tenant ids: B previews and executes B's own
    row while A's identical row keeps its values and its history.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        tenant_b = seed["tenant_b"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-TA", "same@example.com", "+31-6-930"
        )
        b_id = await _insert_person(
            admin, tenant_b["tenant_id"], "PRS-TB", "same@example.com", "+31-6-931"
        )
        app_b = app_for(tenant_b, FakeS3())
        _, run = await _preview(
            app_b, {"kind": "document", "entity": "t71.Person", "document_id": str(b_id)}
        )
        executed = await _execute(app_b, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        after_b = await _person(admin, b_id)
        assert after_b["email"] is None
        assert after_b["phone"] is None
        for text in await _audit_texts(admin, b_id):
            assert "same@example.com" not in text
        kept = await admin.fetchrow(
            "SELECT email, phone FROM t71.person WHERE tenant_id = $1", tenant_a["tenant_id"]
        )
        assert dict(kept) == {"email": "same@example.com", "phone": "+31-6-930"}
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
        assert (await _person(admin, person_id))["email"] is None
        assert (await admin.fetchrow("SELECT ssn FROM t71.line WHERE id = $1", line_id))[
            "ssn"
        ] is None
        # The note has no personal fields: untouched, link intact.
        note = await admin.fetchrow("SELECT body, person FROM t71.note WHERE id = $1", note_id)
        assert note["body"] == "call back soon"
        assert note["person"] == person_id
    finally:
        await admin.close()


async def test_subject_scope_reaches_a_companys_own_field_on_rows(seed: dict[str, Any]) -> None:
    """A field a company added to a row type and marked personal (issue #554)."""
    from erp_core.metadata.compiler import invalidate_all_cached

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        payload = {"name": "contact", "type": "data", "personal_data": True}
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, 't71.Line', 'custom_field', $2::jsonb)",
            tenant_a["tenant_id"],
            json.dumps(payload),
        )
        invalidate_all_cached()
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-ROW", "rows@example.com", "+31-6-730"
        )
        line_id = await _insert_line(admin, tenant_a["tenant_id"], person_id, "333-22-1111")
        await admin.execute(
            "UPDATE t71.line SET custom = $2::jsonb WHERE id = $1",
            line_id,
            json.dumps({"contact": "Bobby Tables"}),
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)}
        )
        assert "contact" in run["preview"]["entities"]["t71.Line"]["personal_fields"]
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        custom = await admin.fetchval("SELECT custom FROM t71.line WHERE id = $1", line_id)
        assert "Bobby" not in str(custom)
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE target = 't71.Line'")
        invalidate_all_cached()
        await admin.close()


@pytest.mark.parametrize("kind", ["document", "entity", "subject"])
async def test_the_rows_of_a_document_belong_to_every_run(seed: dict[str, Any], kind: str) -> None:
    """In the preview, the confirmation, the record, its history and the copies (issue #599)."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"], FakeS3())
        lines = [{"label": "a", "ssn": "111-22-3333"}, {"label": "b", "ssn": "removed-1"}]
        person = await _new_person(app, email="rows@example.com", lines=lines)
        kept = person["lines"][0]
        saved = await _save(app, person["id"], lines=[{"id": kept["id"], "label": "a"}])
        assert saved.status_code == 200, saved.text
        scope = {"kind": kind, "entity": "t71.Person"}
        if kind != "entity":
            other = await _new_person(app, lines=[{"label": "c", "ssn": "somebody-else"}])
            scope["document_id"] = person["id"]

        _, run = await _preview(app, scope)
        assert run["preview"]["entities"]["t71.Line"]["rows"] == 1
        assert run["preview"]["entities"]["t71.Line"]["fields"] == {"ssn": 1}
        assert run["confirmation"] == "ANONYMIZE 2 ROWS"
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        assert executed.json()["result"]["entities"]["t71.Line"]["rows"] == 1
        assert executed.json()["result"]["removed_rows_scrubbed"] == 2

        shown = await request(app, "GET", "/api/v1/resource/t71.Person/" + person["id"])
        assert [(row["label"], row["ssn"]) for row in shown.json()["lines"]] == [("a", None)]
        for table in ("audit.change_log", "events.outbox"):
            rows = await admin.fetch(
                f"SELECT t::text AS row FROM {table} AS t WHERE tenant_id = $1",  # noqa: S608
                seed["tenant_a"]["tenant_id"],
            )
            texts = " ".join(row["row"] for row in rows)
            assert "111-22-3333" not in texts and "removed-1" not in texts
            assert kind == "entity" or "somebody-else" in texts
        if kind != "entity":
            shown = await request(app, "GET", "/api/v1/resource/t71.Person/" + other["id"])
            assert shown.json()["lines"][0]["ssn"] == "somebody-else"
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


async def test_a_run_whose_process_was_killed_ends_as_failed(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin, tenant_a = await _admin(), seed["tenant_a"]
    monkeypatch.setattr(compliance_jobs, "get_s3_client", lambda _settings: FakeS3())
    try:
        app = app_for(tenant_a, FakeS3())
        runs = []
        for hours in (23, 25):
            _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
            await admin.execute(
                "UPDATE compliance.anonymization_run SET status = 'running',"
                " updated_at = now() - make_interval(hours => $2) WHERE id = $1",
                UUID(run["id"]),
                hours,
            )
            runs.append(run["id"])
        context = SimpleNamespace(connection=admin, tenant_id=str(tenant_a["tenant_id"]))
        assert (await compliance_jobs.purge_expired(context))["runs_lost"] == 1
        ended = []
        for run_id in runs:
            shown = await request(app, "GET", f"/api/v1/compliance/anonymizations/{run_id}")
            ended.append((shown.json()["status"], shown.json()["error"]))
        # The first one may still be at work.
        assert ended == [("running", None), ("failed", "interrupted")]
        # It was at work after all.
        await compliance_tables.finish_run(
            admin, tenant_id=tenant_a["tenant_id"], run_id=UUID(runs[1]), result={}
        )
        shown = await request(app, "GET", f"/api/v1/compliance/anonymizations/{runs[1]}")
        assert (shown.json()["status"], shown.json()["error"]) == ("done", None)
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
            await admin.fetchval("SELECT status FROM core.attachment WHERE id = $1", attachment_id)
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
        assert executed2.json()["result"]["attachments_deleted"] == [str(attachment_id)]
        assert key not in fake.objects
        assert (
            await admin.fetchval("SELECT status FROM core.attachment WHERE id = $1", attachment_id)
            == "deleted"
        )
    finally:
        await admin.close()


@pytest.mark.parametrize("fails_after_the_files", [False, True])
async def test_a_failed_run_can_be_repeated_to_the_end(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch, fails_after_the_files: bool
) -> None:
    """Files cannot be brought back, so they go last; and a repeat finds them gone."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-RP", "repeat@example.com", "+31-6-745"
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
        scope = {
            "kind": "document",
            "entity": "t71.Person",
            "document_id": str(person_id),
            "include_attachments": True,
        }

        async def _fails(*_: Any, **__: Any) -> None:
            raise errors.ConflictError("another step failed")

        async def _state() -> tuple[Any, Any]:
            return (
                await admin.fetchval("SELECT email FROM t71.person WHERE id = $1", person_id),
                await admin.fetchval(
                    "SELECT status FROM core.attachment WHERE id = $1", attachment_id
                ),
            )

        _, run = await _preview(app, scope)
        with monkeypatch.context() as broken:
            if fails_after_the_files:
                broken.setattr(compliance_tables, "finish_run", _fails)
            else:
                broken.setattr(FeaturesView, "call", _fails)
            failed = await _execute(app, run["id"], run["confirmation"])
        assert failed.status_code == 409, failed.text
        # Nothing of the failed run is left but, at worst, the deleted file.
        assert await _state() == ("repeat@example.com", "attached")
        assert (key in fake.objects) is not fails_after_the_files

        _, again = await _preview(app, scope)
        executed = await _execute(app, again["id"], again["confirmation"])
        assert executed.status_code == 200, executed.text
        assert executed.json()["result"]["attachments_deleted"] == [str(attachment_id)]
        email, status = await _state()
        assert email != "repeat@example.com"
        assert status == "deleted"
        assert key not in fake.objects
    finally:
        await admin.close()


async def test_files_that_can_show_the_person_go_with_the_run(seed: dict[str, Any]) -> None:
    """Exports, uploads and report files are copies the run cannot rewrite."""
    admin = await _admin()
    tenant_id = seed["tenant_a"]["tenant_id"]
    user_id = seed["tenant_a"]["user_id"]
    try:
        await _enable(admin, tenant_id, "import_export", "reporting")
        person_id = await _insert_person(admin, tenant_id, "PRS-FL", "file@example.com", "+31")
        await admin.execute(
            "INSERT INTO import_export.transfer_job (tenant_id, kind, entity_key, status,"
            " requested_by, result_data, expires_at, created_at, updated_at) VALUES"
            " ($1, 'export', 't71.Person', 'done', $2, 'file@example.com',"
            " now() + interval '7 days', now(), now())",
            tenant_id,
            user_id,
        )
        await admin.execute(
            "INSERT INTO reporting.report_run (tenant_id, name, entity_key, kind, format, status,"
            " requested_by, result_key, expires_at) VALUES ($1, 'RPTR-1', 't71.Person', 'export',"
            " 'csv', 'done', $2, 'k', now() + interval '7 days')",
            tenant_id,
            user_id,
        )

        async def _files() -> tuple[Any, Any, Any]:
            job = await admin.fetchrow(
                "SELECT status, result_data FROM import_export.transfer_job WHERE tenant_id = $1",
                tenant_id,
            )
            run = await admin.fetchval(
                "SELECT status FROM reporting.report_run WHERE tenant_id = $1", tenant_id
            )
            assert job is not None
            return job["status"], job["result_data"], run

        app = app_for(seed["tenant_a"], FakeS3())
        scope = {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        _, run = await _preview(app, scope)
        assert await _files() == ("done", b"file@example.com", "done")
        assert run["files_left"] == []
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        assert executed.json()["result"]["files_left"] == []
        assert await _files() == ("expired", None, "expired")
    finally:
        await admin.execute(
            "DELETE FROM import_export.transfer_job WHERE tenant_id = $1", tenant_id
        )
        await admin.execute("DELETE FROM reporting.report_run WHERE tenant_id = $1", tenant_id)
        await admin.close()


async def test_a_run_names_the_modules_whose_files_it_does_not_reach(seed: dict[str, Any]) -> None:
    """Import and export was in use and is off now; Reporting was never on."""
    admin = await _admin()
    tenant_id = seed["tenant_a"]["tenant_id"]
    try:
        await _enable(admin, tenant_id, "import_export")
        await admin.execute(
            "UPDATE meta.tenant_module SET state = 'disabled'"
            " WHERE tenant_id = $1 AND module = 'import_export'",
            tenant_id,
        )
        invalidate_feature_cache()
        person_id = await _insert_person(admin, tenant_id, "PRS-FO", "off@example.com", "+32")
        app = app_for(seed["tenant_a"], FakeS3())
        scope = {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        _, run = await _preview(app, scope)
        assert run["files_left"] == ["import_export"]
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        assert executed.json()["result"]["files_left"] == ["import_export"]
    finally:
        invalidate_feature_cache()
        await admin.close()


async def test_anonymization_log_is_append_only(seed: dict[str, Any]) -> None:
    """The audit trail cannot be rewritten: the write hooks refuse it (raw SQL is CI-guarded)."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        tenant_id = tenant_a["tenant_id"]
        person_id = await _insert_person(admin, tenant_id, "PRS-LG", "log@example.com", "+31-6-750")
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        run_id = UUID(run["id"])
        # The compliance write hook (issue #357) refuses even a session whose
        # grants would allow it (a superuser) when it writes through the layer.
        conn = TenantConnection(admin, tenant_id)
        with pytest.raises(errors.ImmutableDocument, match="append-only"):
            await update_where(conn, ANONYMIZATION_LOG, {"rows_affected": 0}, {"run_id": run_id})
        with pytest.raises(errors.ImmutableDocument, match="append-only"):
            await delete_where(conn, ANONYMIZATION_LOG, {"run_id": run_id})
        # Deleting the run would cascade into the log past the layer.
        with pytest.raises(errors.ImmutableDocument, match="append-only"):
            await delete_where(conn, ANONYMIZATION_RUN, {"id": run_id})
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM compliance.anonymization_log WHERE run_id = $1", run_id
            )
            == 1
        )
    finally:
        await admin.close()


async def test_filter_scope_stores_shape_only(seed: dict[str, Any]) -> None:
    """A personal value in the filter never lands in a run or log row."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        secret = "shape-only-x1@example.com"
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-F1", secret, "+31-6-810"
        )
        app = app_for(tenant_a, FakeS3())
        scope = {
            "kind": "entity",
            "entity": "t71.Person",
            "filters": json.dumps({"field": "status", "op": "=", "value": "Active"}),
        }
        _, run = await _preview(app, scope)
        assert run["preview"]["total_rows"] == 1
        stored_scope = run["scope"]
        assert stored_scope["filters"] == {
            "field": "status",
            "op": "=",
            "value_type": "string",
        }
        assert secret not in json.dumps(run)
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        stored = await admin.fetchrow(
            "SELECT scope, preview FROM compliance.anonymization_run WHERE id = $1",
            UUID(run["id"]),
        )
        assert secret not in json.dumps(dict(stored))
        logs = await admin.fetch(
            "SELECT scope, fields FROM compliance.anonymization_log WHERE run_id = $1",
            UUID(run["id"]),
        )
        assert logs, "the execution is audited"
        for entry in logs:
            assert secret not in json.dumps(dict(entry))
            assert list(entry["fields"]) != []
        assert (await _person(admin, person_id))["email"] is None
    finally:
        await admin.close()


async def _insert_crm_customer(
    admin: asyncpg.Connection, tenant_id: UUID, name: str, email: str
) -> UUID:
    doc_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO crm.customer (id, tenant_id, name, customer_name, email, status)"
        " VALUES ($1, $2, $3, $4, $5, 'Active')",
        doc_id,
        tenant_id,
        name,
        name,
        email,
    )
    return doc_id


async def _enable_module(admin: asyncpg.Connection, tenant_id: UUID, module: str) -> None:
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')"
        " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'enabled'",
        tenant_id,
        module,
    )


async def test_personal_filter_refused(seed: dict[str, Any]) -> None:
    """Filters on personal data fail closed with guidance (#71)."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        app = app_for(tenant_a, FakeS3())
        response = await request(
            app,
            "POST",
            "/api/v1/compliance/anonymizations/preview",
            json={
                "kind": "entity",
                "entity": "t71.Person",
                "filters": json.dumps({"field": "email", "op": "=", "value": "x@example.com"}),
            },
        )
        assert response.status_code == 400, response.text
        assert "personal" in response.text.lower()
    finally:
        await admin.close()


@pytest.mark.parametrize("scope_kind", ["document", "entity", "subject"])
async def test_crm_unique_emails_anonymize_cleanly(seed: dict[str, Any], scope_kind: str) -> None:
    """Two customers under the unique lower(email) index: no abort (#71)."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _enable_module(admin, tenant_a["tenant_id"], "crm")
        first = await _insert_crm_customer(
            admin, tenant_a["tenant_id"], "CUST-U1", "unique1@example.com"
        )
        second = await _insert_crm_customer(
            admin, tenant_a["tenant_id"], "CUST-U2", "unique2@example.com"
        )
        app = app_for(tenant_a, FakeS3())
        if scope_kind == "document":
            scopes = [
                {"kind": "document", "entity": "crm.Customer", "document_id": str(first)},
                {"kind": "document", "entity": "crm.Customer", "document_id": str(second)},
            ]
        elif scope_kind == "entity":
            scopes = [{"kind": "entity", "entity": "crm.Customer"}]
        else:
            scopes = [
                {"kind": "subject", "entity": "crm.Customer", "document_id": str(first)},
                {"kind": "subject", "entity": "crm.Customer", "document_id": str(second)},
            ]
        for scope in scopes:
            _, run = await _preview(app, scope)
            executed = await _execute(app, run["id"], run["confirmation"])
            assert executed.status_code == 200, executed.text
            assert executed.json()["status"] == "done", executed.json()
        remaining = await admin.fetchval(
            "SELECT count(*) FROM crm.customer WHERE tenant_id = $1 AND email IS NOT NULL",
            tenant_a["tenant_id"],
        )
        assert remaining == 0
    finally:
        await admin.close()


async def test_required_unique_fields_get_random_markers(seed: dict[str, Any]) -> None:
    """Required unique personal columns get distinct random markers (#71)."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        # Required + single-column unique email: the run must mint distinct
        # random markers instead of one shared fixed marker.
        await admin.execute(
            "UPDATE meta.field SET required = true"
            " WHERE entity_key = 't71.Person' AND fieldname = 'email'"
        )
        await admin.execute("CREATE UNIQUE INDEX t71_uniq_email ON t71.person (email)")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        first = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-R1", "r1@example.com", "+31-6-811"
        )
        second = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-R2", "r2@example.com", "+31-6-822"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
        assert run["preview"]["total_rows"] == 2
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        assert executed.json()["status"] == "done", executed.json()
        emails = await admin.fetch(
            "SELECT email FROM t71.person WHERE tenant_id = $1 ORDER BY email",
            tenant_a["tenant_id"],
        )
        markers = [row["email"] for row in emails]
        assert all(marker and marker != "[redacted]" for marker in markers)
        assert len(set(markers)) == 2
        assert first is not None
        assert second is not None
    finally:
        await admin.close()


async def _assert_pool_window_shut(
    admin: asyncpg.Connection, tenant_id: UUID, doc_id: UUID
) -> None:
    """Every engine-pool connection sees an empty anonymization window.

    Drains the pool so the check hits the very connections the API
    requests just used (a session-level leak would poison one of them):
    the setting reads empty everywhere, and a plain update of a submitted
    personal column through the data layer is rejected by the kernel's
    lifecycle rule -- which only holds when the window is really shut.
    """
    from erp_core.db import get_pool

    pool = await get_pool()
    conns = [await pool.acquire() for _ in range(pool.get_max_size())]
    try:
        for conn in conns:
            async with conn.transaction():
                leaked = await conn.fetchval(
                    "SELECT nullif(current_setting('app.anonymize_entity', true), '')"
                )
                assert leaked is None, "anonymization setting leaked into a pooled session"
                with pytest.raises(errors.ValidationError, match="rejected by the database"):
                    await sdk.update(
                        sdk.TenantConnection(conn, tenant_id),
                        _PERSON_TABLE,
                        doc_id,
                        {"email": "leak@example.com"},
                    )
    finally:
        for conn in conns:
            await pool.release(conn)


async def test_anonymize_setting_does_not_leak_across_requests(seed: dict[str, Any]) -> None:
    """The GUC window never escapes the request, success or failure.

    After a successful execute and after a failed one, the pooled
    connections the API used read an empty setting and reject a plain
    UPDATE: a session-level leak (or a reset skipped on an aborted
    transaction) would let the UPDATE through on the poisoned session.
    """
    import erp_compliance.anonymize as anonymize_module

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        ok_id = await _insert_person(
            admin,
            tenant_a["tenant_id"],
            "PRS-NL1",
            "nl1@example.com",
            "+31-6-910",
            submitted=True,
        )
        fail_id = await _insert_person(
            admin,
            tenant_a["tenant_id"],
            "PRS-NL2",
            "nl2@example.com",
            "+31-6-911",
            submitted=True,
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(ok_id)}
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        await _assert_pool_window_shut(admin, tenant_a["tenant_id"], ok_id)
        real_update = anonymize_module._update_personal_row

        async def _boom(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("injected leak-probe failure")

        anonymize_module._update_personal_row = _boom  # type: ignore[assignment]
        try:
            _, run2 = await _preview(
                app,
                {"kind": "document", "entity": "t71.Person", "document_id": str(fail_id)},
            )
            failed = await request(
                app,
                "POST",
                "/api/v1/compliance/anonymizations/execute",
                json=_confirmed(run2["id"], run2["confirmation"]),
                expect_server_error=True,
            )
            assert failed.status_code == 500, failed.text
        finally:
            anonymize_module._update_personal_row = real_update  # type: ignore[assignment]
        await _assert_pool_window_shut(admin, tenant_a["tenant_id"], fail_id)
    finally:
        await admin.close()


async def test_audit_scrub_guard_rejects_unsafe_updates(seed: dict[str, Any]) -> None:
    """The audit log's append-only hook, exercised where each check bites.

    On the engine's connection a ``diff`` rewrite outside ``audit_scrub``
    is refused and inside it succeeds; ``actor``/``action`` writes stay
    refused inside the scrub. Postgres grants nothing here (one application
    role, issue #362): the hook alone judges. Neutering the hook (or either
    of its checks) lets a forbidden write through and fails this test
    (issue #357, formerly a trigger).
    """
    admin = await _admin()
    engine = await asyncpg.connect(ENGINE_DSN)
    # Everything below rolls back: the fixture stays pristine.
    admin_tx, engine_tx = admin.transaction(), engine.transaction()
    await admin_tx.start()
    await engine_tx.start()
    try:
        tenant_id = seed["tenant_a"]["tenant_id"]
        as_engine = TenantConnection(engine, tenant_id)
        row = await insert(
            as_engine,
            CHANGE_LOG,
            {"entity": "t71.person", "action": "insert", "diff": json.dumps({"a": 1})},
        )
        key = (row["id"], row["created_at"])
        with pytest.raises(errors.ImmutableDocument, match="anonymization service"):
            await update(as_engine, CHANGE_LOG, key, {"diff": "{}"})
        with audit_scrub():
            assert await update(as_engine, CHANGE_LOG, key, {"diff": "{}"}) is not None
        # Only the hook judges the column check: actor/action stay refused
        # inside the scrub.
        as_admin = TenantConnection(admin, tenant_id)
        own = await insert(
            as_admin,
            CHANGE_LOG,
            {"entity": "t71.person", "action": "insert", "diff": json.dumps({"b": 2})},
        )
        own_key = (own["id"], own["created_at"])
        with audit_scrub(), pytest.raises(errors.ImmutableDocument, match="only rewrite"):
            await update(as_admin, CHANGE_LOG, own_key, {"actor": uuid.uuid4()})
        with audit_scrub(), pytest.raises(errors.ImmutableDocument, match="only rewrite"):
            await update(as_admin, CHANGE_LOG, own_key, {"action": "delete"})
    finally:
        await engine_tx.rollback()
        await admin_tx.rollback()
        await engine.close()
        await admin.close()


async def test_log_records_only_committed_erasures(seed: dict[str, Any]) -> None:
    """Aborting on the second entity rolls everything back: no log rows."""
    import erp_compliance.anonymize as anonymize_module

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-FI", "fail@example.com", "+31-6-830"
        )
        await _insert_line(admin, tenant_a["tenant_id"], person_id, "555-66-7777")
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "subject", "entity": "t71.Person", "document_id": str(person_id)}
        )
        assert run["preview"]["total_rows"] == 2
        real_update = anonymize_module._update_personal_row
        calls = 0

        async def _fail_on_second(*args: Any, **kwargs: Any) -> None:
            nonlocal calls
            calls += 1
            if calls >= 2:
                raise RuntimeError("injected failure on the second entity")
            await real_update(*args, **kwargs)

        anonymize_module._update_personal_row = _fail_on_second  # type: ignore[assignment]
        try:
            executed = await request(
                app,
                "POST",
                "/api/v1/compliance/anonymizations/execute",
                json=_confirmed(run["id"], run["confirmation"]),
                expect_server_error=True,
            )
        finally:
            anonymize_module._update_personal_row = real_update  # type: ignore[assignment]
        assert executed.status_code == 500, executed.text
        assert (await _person(admin, person_id))["email"] == "fail@example.com"
        # The child row was rewritten first, then rolled back with the rest.
        line_ssn = await admin.fetchval("SELECT ssn FROM t71.line WHERE parent_id = $1", person_id)
        assert line_ssn == "555-66-7777"
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM compliance.anonymization_log WHERE run_id = $1",
                UUID(run["id"]),
            )
            == 0
        )
        # Terminal failure state: the claim committed through the side
        # channel (so no silent 'preview' reset), the data rolled back,
        # no audit rows were written, and the error is recorded.
        status = await request(app, "GET", "/api/v1/compliance/anonymizations/" + run["id"])
        assert status.json()["status"] == "failed"
        # Only what kind of error it was: the message could quote a record (#568).
        assert status.json()["error"] == "RuntimeError"
    finally:
        await admin.close()


async def test_swapped_rows_fail_closed(seed: dict[str, Any]) -> None:
    """Same counts but different ids: execute refuses the unreviewed set."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        first = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-SW1", "sw1@example.com", "+31-6-840"
        )
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-SW2", "sw2@example.com", "+31-6-841"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
        assert run["preview"]["total_rows"] == 2
        await admin.execute("DELETE FROM t71.person WHERE id = $1", first)
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-SW3", "sw3@example.com", "+31-6-842"
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 409, executed.text
        remaining = await admin.fetch(
            "SELECT email FROM t71.person WHERE tenant_id = $1 ORDER BY email",
            tenant_a["tenant_id"],
        )
        assert [row["email"] for row in remaining] == ["sw2@example.com", "sw3@example.com"]
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM compliance.anonymization_log WHERE run_id = $1",
                UUID(run["id"]),
            )
            == 0
        )
    finally:
        await admin.close()


async def test_concurrent_executes_single_winner(seed: dict[str, Any]) -> None:
    """Three concurrent executes: one runs, two fail closed with 409."""
    import asyncio as _asyncio

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-CC1", "cc1@example.com", "+31-6-850"
        )
        await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-CC2", "cc2@example.com", "+31-6-851"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
        # Bounded: a claim/lock regression must fail, never hang the suite.
        results = await _asyncio.wait_for(
            _asyncio.gather(
                _execute(app, run["id"], run["confirmation"]),
                _execute(app, run["id"], run["confirmation"]),
                _execute(app, run["id"], run["confirmation"]),
            ),
            timeout=180,
        )
        codes = sorted(response.status_code for response in results)
        assert codes == [200, 409, 409], [response.text for response in results]
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM t71.person WHERE tenant_id = $1 AND email IS NOT NULL",
                tenant_a["tenant_id"],
            )
            == 0
        )
    finally:
        await admin.close()


async def test_concurrent_executes_fail_fast_under_load(seed: dict[str, Any]) -> None:
    """Ten parallel executes never stall the API: fast 200s and 503s.

    Each execute owns its run, so every admitted request succeeds; the
    per-process cap answers 503 + Retry-After to the overflow instead
    of queueing behind the engine pool. A normal request on the same
    app still succeeds afterwards.
    """
    import asyncio as _asyncio
    import time as _time

    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        app = app_for(tenant_a, FakeS3())
        person_ids: list[str] = []
        for index in range(10):
            person_ids.append(
                str(
                    await _insert_person(
                        admin,
                        tenant_a["tenant_id"],
                        "PRS-LOAD" + str(index),
                        "load" + str(index) + "@example.com",
                        "+31-6-95" + str(index),
                    )
                )
            )
        # All previews after all inserts: the preview hash binds the
        # dataset, so an insert between preview and execute must 409.
        runs: list[dict[str, Any]] = []
        for person_id in person_ids:
            _, run = await _preview(
                app,
                {"kind": "document", "entity": "t71.Person", "document_id": person_id},
            )
            runs.append(run)
        started = _time.monotonic()
        results = await _asyncio.wait_for(
            _asyncio.gather(
                *(_execute(app, run["id"], run["confirmation"]) for run in runs),
                return_exceptions=True,
            ),
            timeout=180,
        )
        elapsed = _time.monotonic() - started
        codes = sorted(
            result.status_code for result in results if not isinstance(result, BaseException)
        )
        assert set(codes) <= {200, 503}, codes
        assert codes.count(200) >= 1, codes
        assert elapsed < 120, elapsed
        listed = await request(app, "GET", "/api/v1/compliance/anonymizations")
        assert listed.status_code == 200, listed.text
    finally:
        await admin.close()


async def test_s3_delete_failure_keeps_key_and_reports(seed: dict[str, Any]) -> None:
    """A failed attachment delete keeps the row and reports the failure."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-DF", "df@example.com", "+31-6-860"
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

        class FailingS3(FakeS3):
            def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
                raise RuntimeError("storage is down")

        failing = FailingS3()
        failing.objects[key] = b"png-bytes"
        app = app_for(tenant_a, failing)
        _, run = await _preview(
            app,
            {
                "kind": "document",
                "entity": "t71.Person",
                "document_id": str(person_id),
                "include_attachments": True,
            },
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        result = executed.json()["result"]
        assert result["attachments_deleted"] == []
        assert len(result["attachments_failed"]) == 1
        assert (
            await admin.fetchval("SELECT status FROM core.attachment WHERE id = $1", attachment_id)
            == "attached"
        )
    finally:
        await admin.close()


async def test_execute_refuses_what_was_not_previewed(seed: dict[str, Any]) -> None:
    """Only what was previewed runs.

    Another record or other filters than the run's are refused, and the run
    stays usable.
    """
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        first = await _insert_person(admin, tenant_a["tenant_id"], "PRS-A", "a@example.com", "+1")
        second = await _insert_person(admin, tenant_a["tenant_id"], "PRS-B", "b@example.com", "+2")
        app = app_for(tenant_a, FakeS3())
        scope = {"kind": "document", "entity": "t71.Person", "document_id": str(first)}
        _, run = await _preview(app, scope)
        assert run["record"]["id"] == str(first)
        assert run["record"]["name"] == "PRS-A"
        stored = await request(app, "GET", "/api/v1/compliance/anonymizations/" + run["id"])
        assert "record" not in stored.json() and "PRS-A" not in stored.text

        others = [
            {**scope, "document_id": str(second)},
            {**scope, "kind": "subject"},
            {**scope, "include_attachments": True},
        ]
        for other in others:
            _PREVIEWED[run["id"]] = other
            refused = await _execute(app, run["id"], run["confirmation"])
            assert refused.status_code == 409, (other, refused.text)

        unconfirmed = await request(
            app,
            "POST",
            "/api/v1/compliance/anonymizations/execute",
            json={"run_id": run["id"], "confirmation": run["confirmation"]},
        )
        assert unconfirmed.status_code == 409, unconfirmed.text

        named = {
            "kind": "entity",
            "entity": "t71.Person",
            "filters": json.dumps({"field": "name", "op": "=", "value": "PRS-A"}),
        }
        _, by_filter = await _preview(app, named)
        _PREVIEWED[by_filter["id"]] = {
            **named,
            "filters": json.dumps({"field": "name", "op": "=", "value": "PRS-B"}),
        }
        refused = await _execute(app, by_filter["id"], by_filter["confirmation"])
        assert refused.status_code == 409, refused.text

        for doc_id, email in ((first, "a@example.com"), (second, "b@example.com")):
            assert (await _person(admin, doc_id))["email"] == email
        _PREVIEWED[by_filter["id"]] = named
        executed = await _execute(app, by_filter["id"], by_filter["confirmation"])
        assert executed.status_code == 200, executed.text
        assert (await _person(admin, first))["email"] != "a@example.com"
        assert (await _person(admin, second))["email"] == "b@example.com"
    finally:
        await admin.close()


async def test_expired_preview_cannot_execute(seed: dict[str, Any]) -> None:
    """A preview past its TTL fails closed with 409 and changes nothing."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-EP", "ep@example.com", "+31-6-870"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        await admin.execute(
            "UPDATE compliance.anonymization_run SET expires_at = now() - interval '1 hour'"
            " WHERE id = $1",
            uuid.UUID(run["id"]),
        )
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 409, executed.text
        assert (await _person(admin, person_id))["email"] == "ep@example.com"
    finally:
        await admin.close()


async def test_double_execute_is_rejected(seed: dict[str, Any]) -> None:
    """Execute is once-only: the second call fails closed."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-DE", "de@example.com", "+31-6-871"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        first = await _execute(app, run["id"], run["confirmation"])
        assert first.status_code == 200, first.text
        second = await _execute(app, run["id"], run["confirmation"])
        assert second.status_code == 400, second.text
    finally:
        await admin.close()


async def test_cancel_before_execute_aborts(seed: dict[str, Any]) -> None:
    """A cancelled preview never executes."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        person_id = await _insert_person(
            admin, tenant_a["tenant_id"], "PRS-CX", "cx@example.com", "+31-6-872"
        )
        app = app_for(tenant_a, FakeS3())
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": str(person_id)}
        )
        cancelled = await request(
            app, "POST", "/api/v1/compliance/anonymizations/" + run["id"] + "/cancel"
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 409, executed.text
        assert (await _person(admin, person_id))["email"] == "cx@example.com"
    finally:
        await admin.close()


FIELDS = "/api/v1/meta/t71.Person/custom-fields"


async def _add_field(app: Any, name: str, fieldtype: str = "data") -> None:
    created = await request(
        app, "POST", FIELDS, json={"name": name, "label": name, "type": fieldtype}
    )
    assert created.status_code == 201, created.text


async def _new_person(app: Any, **values: Any) -> dict[str, Any]:
    created = await request(
        app,
        "POST",
        "/api/v1/resource/t71.Person",
        json={"full_name": "Ann", "status": "Active", **values},
    )
    assert created.status_code == 201, created.text
    document: dict[str, Any] = created.json()
    return document


async def _custom(admin: asyncpg.Connection, table: str, row_id: Any) -> dict[str, Any]:
    stored = await admin.fetchval(
        f"SELECT custom::text FROM t71.{table} WHERE id = $1",  # noqa: S608 a test table
        UUID(str(row_id)),
    )
    values: dict[str, Any] = json.loads(stored)
    return values


async def test_values_of_deleted_custom_fields_go_from_records_and_history(
    seed: dict[str, Any],
) -> None:
    """A new field of the same name would show them again (issue #482)."""
    admin = await _admin()
    try:
        tenant_a = seed["tenant_a"]
        app = app_for(tenant_a, FakeS3())
        await _add_field(app, "grade")
        await _add_field(app, "hobby")
        person = await _new_person(app, email="ann@example.com", grade="tall", hobby="chess")
        bystander = await _new_person(app, grade="short")
        line_id = await _insert_line(admin, tenant_a["tenant_id"], UUID(person["id"]), "1-2-3")
        note_id = await _insert_note(admin, tenant_a["tenant_id"], UUID(person["id"]))
        for table, row_id in (("line", line_id), ("note", note_id)):
            await admin.execute(
                f"UPDATE t71.{table} SET custom = $2 WHERE id = $1",  # noqa: S608 a test table
                row_id,
                json.dumps({"nobodys": "secret", "zero": 0, "no": False, "empty": ""}),
            )
        await admin.execute("UPDATE t71.person SET docstatus = 1 WHERE id = $1", UUID(person["id"]))
        assert (await request(app, "DELETE", FIELDS + "/grade")).status_code == 204
        # Another tenant's field of that name does not own the value.
        await _add_field(app_for(seed["tenant_b"], FakeS3()), "grade")

        _, run = await _preview(
            app, {"kind": "subject", "entity": "t71.Person", "document_id": person["id"]}
        )
        previewed = {
            entity: counts["deleted_fields"]
            for entity, counts in run["preview"]["entities"].items()
        }
        assert previewed == {
            "t71.Person": {"grade": 1},
            "t71.Line": {"nobodys": 1, "zero": 1, "no": 1},
            "t71.Note": {"nobodys": 1, "zero": 1, "no": 1},
        }
        assert "tall" not in json.dumps(run)

        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        result = executed.json()["result"]
        assert result["entities"]["t71.Note"]["rows"] == 1  # it has no personal field
        assert result["entities"]["t71.Person"]["deleted_fields"] == {"grade": 1}
        assert await _custom(admin, "person", person["id"]) == {"hobby": "chess"}
        assert await _custom(admin, "line", line_id) == {"empty": ""}
        assert await _custom(admin, "note", note_id) == {"empty": ""}
        assert await _custom(admin, "person", bystander["id"]) == {"grade": "short", "hobby": None}
        history = " ".join(await _audit_texts(admin, UUID(person["id"])))
        assert "tall" not in history
        assert "chess" in history
        for row_id in (line_id, note_id):
            assert "secret" not in " ".join(await _audit_texts(admin, row_id))
        logged = await admin.fetchval(
            "SELECT fields FROM compliance.anonymization_log"
            " WHERE run_id = $1 AND entity_key = 't71.Person'",
            UUID(run["id"]),
        )
        assert set(logged) == {"email", "phone", "grade"}

        await _add_field(app, "grade")
        shown = await request(app, "GET", "/api/v1/resource/t71.Person/" + person["id"])
        assert shown.json().get("grade") is None
    finally:
        await admin.close()


async def test_history_older_than_the_field_of_its_name_is_scrubbed(seed: dict[str, Any]) -> None:
    """The name is in use again, with another type; the old values are not its own."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"], FakeS3())
        await _add_field(app, "grade")
        person = await _new_person(app, grade="tall")
        assert (await request(app, "DELETE", FIELDS + "/grade")).status_code == 204
        cleared = await request(app, "POST", FIELDS + "/grade/clear-values", json={"records": 1})
        assert cleared.status_code == 200, cleared.text
        await _add_field(app, "grade", "int")
        path = "/api/v1/resource/t71.Person/" + person["id"]
        version = (await request(app, "GET", path)).json()["version"]
        saved = await request(app, "PATCH", path, json={"version": version, "grade": 4711})
        assert saved.status_code == 200, saved.text
        assert "tall" in " ".join(await _audit_texts(admin, UUID(person["id"])))

        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": person["id"]}
        )
        assert run["preview"]["entities"]["t71.Person"]["deleted_fields"] == {}
        executed = await _execute(app, run["id"], run["confirmation"])
        assert executed.status_code == 200, executed.text
        history = " ".join(await _audit_texts(admin, UUID(person["id"])))
        assert "tall" not in history
        assert "4711" in history
        assert await _custom(admin, "person", person["id"]) == {"grade": 4711}
    finally:
        await admin.close()


async def test_a_field_deleted_after_the_preview_stops_the_run(seed: dict[str, Any]) -> None:
    """The person confirmed a number without its values."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"], FakeS3())
        await _add_field(app, "grade")
        person = await _new_person(app, grade="tall")
        _, run = await _preview(
            app, {"kind": "document", "entity": "t71.Person", "document_id": person["id"]}
        )
        assert (await request(app, "DELETE", FIELDS + "/grade")).status_code == 204
        refused = await _execute(app, run["id"], run["confirmation"])
        assert refused.status_code == 409, refused.text
        assert await _custom(admin, "person", person["id"]) == {"grade": "tall"}
    finally:
        await admin.close()


# ---------------------------------------------------------------------------
# People who save the records while a run anonymizes them (issue #482)
# ---------------------------------------------------------------------------
PERSON = "/api/v1/resource/t71.Person/"


async def _graded_person(
    app: Any, admin: asyncpg.Connection, seed: dict[str, Any], count: int = 1
) -> list[tuple[str, UUID]]:
    """Persons with a line; each has a value of a deleted field, which a run removes."""
    await _add_field(app, "grade")
    await _add_field(app, "hobby")
    made = []
    for number in range(count):
        person = await _new_person(app, email=f"p{number}@example.com", grade="tall", hobby="chess")
        tenant_id = seed["tenant_a"]["tenant_id"]
        made.append(
            (person["id"], await _insert_line(admin, tenant_id, UUID(person["id"]), "1-2-3"))
        )
    assert (await request(app, "DELETE", FIELDS + "/grade")).status_code == 204
    return made


async def _save(app: Any, person_id: str, **changes: Any) -> Any:
    version = (await request(app, "GET", PERSON + person_id)).json()["version"]
    return await request(app, "PATCH", PERSON + person_id, json={"version": version, **changes})


async def test_a_run_waits_for_a_save_under_way_and_keeps_its_value(seed: dict[str, Any]) -> None:
    """The save is newer than the preview, so the run asks for a new one."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"], FakeS3())
        [(person_id, _)] = await _graded_person(app, admin, seed)
        scope = {"kind": "subject", "entity": "t71.Person", "document_id": person_id}
        _, run = await _preview(app, scope)
        async with hold_rows(
            ADMIN_DSN,
            'UPDATE t71.person SET custom = custom || \'{"hobby": "go"}\','
            " version = version + 1 WHERE id = $1 RETURNING id",
            UUID(person_id),
        ) as queue:
            executing = asyncio.create_task(_execute(app, run["id"], run["confirmation"]))
            await queue.waiting(1)
        refused = await executing
        assert refused.status_code == 409, refused.text
        assert await _custom(admin, "person", person_id) == {"grade": "tall", "hobby": "go"}
        assert (await _person(admin, UUID(person_id)))["email"] == "p0@example.com"

        _, again = await _preview(app, scope)
        executed = await _execute(app, again["id"], again["confirmation"])
        assert executed.status_code == 200, executed.text
        assert await _custom(admin, "person", person_id) == {"hobby": "go"}
    finally:
        await admin.close()


async def test_a_save_waits_for_a_run_and_brings_nothing_back(seed: dict[str, Any]) -> None:
    """The run holds the document before it asks for the line, like a save."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"], FakeS3())
        [(person_id, line_id)] = await _graded_person(app, admin, seed)
        _, run = await _preview(
            app, {"kind": "subject", "entity": "t71.Person", "document_id": person_id}
        )
        async with hold_rows(
            ADMIN_DSN, "SELECT id FROM t71.line WHERE id = $1 FOR UPDATE", line_id
        ) as queue:
            executing = asyncio.create_task(_execute(app, run["id"], run["confirmation"]))
            await queue.waiting(1)
            saving = asyncio.create_task(_save(app, person_id, hobby="go"))
            await queue.waiting(2)
        executed, saved = await executing, await saving
        assert executed.status_code == 200, executed.text
        assert saved.status_code == 409, saved.text
        assert await _custom(admin, "person", person_id) == {"hobby": "chess"}
        assert (await _person(admin, UUID(person_id)))["email"] is None
        assert (await _save(app, person_id, hobby="go")).status_code == 200
        assert await _custom(admin, "person", person_id) == {"hobby": "go"}
    finally:
        await admin.close()


async def test_a_run_over_child_rows_holds_their_documents_first(seed: dict[str, Any]) -> None:
    """The documents are not part of the run. Rows first would be a deadlock with a save.

    The save that waited may hold the erased values, so it is refused; the next one is not.
    """
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"], FakeS3())
        [(person_id, line_id)] = await _graded_person(app, admin, seed)
        _, run = await _preview(app, {"kind": "entity", "entity": "t71.Line"})
        async with hold_rows(
            ADMIN_DSN, "SELECT id FROM t71.line WHERE id = $1 FOR UPDATE", line_id
        ) as queue:
            executing = asyncio.create_task(_execute(app, run["id"], run["confirmation"]))
            await queue.waiting(1)
            changes = {"hobby": "go", "lines": [{"id": str(line_id), "label": "new"}]}
            saving = asyncio.create_task(_save(app, person_id, **changes))
            await queue.waiting(2)
        executed, saved = await executing, await saving
        assert (executed.status_code, saved.status_code) == (200, 409), saved.text
        line = await admin.fetchrow("SELECT label, ssn FROM t71.line WHERE id = $1", line_id)
        assert line["label"] != "new" and line["ssn"] is None
        saved = await _save(app, person_id, **changes)
        assert saved.status_code == 200, saved.text
        line = await admin.fetchrow("SELECT label, ssn FROM t71.line WHERE id = $1", line_id)
        assert tuple(line) == ("new", None)
        assert await _custom(admin, "person", person_id) == {"grade": "tall", "hobby": "go"}
    finally:
        await admin.close()


async def test_a_run_beside_people_who_save_loses_nothing(seed: dict[str, Any]) -> None:
    """Every value somebody got a 200 for is there at the end, and nobody meets a deadlock."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"], FakeS3())
        people = await _graded_person(app, admin, seed, count=8)
        confirmed: dict[str, str] = {}
        refusals: list[str] = []

        async def save_all(order: list[tuple[str, UUID]]) -> None:
            for turn in range(4):
                for person_id, line_id in order:
                    value = uuid.uuid4().hex
                    saved = await _save(
                        app, person_id, hobby=value, lines=[{"id": str(line_id), "label": value}]
                    )
                    if saved.status_code == 200:
                        confirmed[person_id] = value
                    else:
                        refusals.append(f"{turn} {saved.status_code} {saved.text}")

        async def anonymize() -> int:
            _, run = await _preview(app, {"kind": "entity", "entity": "t71.Person"})
            answer = await _execute(app, run["id"], run["confirmation"])
            if answer.status_code != 200:
                refusals.append(f"run {answer.status_code} {answer.text}")
            return int(answer.status_code)

        # Nobody shares a person: a refused save can only be the run's doing.
        saving = asyncio.gather(save_all(people[:4]), save_all(people[:3:-1]))
        while not saving.done():
            await anonymize()
        await saving
        assert await anonymize() == 200
        assert all(" 409 " in refusal for refusal in refusals), refusals
        assert not any("retry it" in refusal for refusal in refusals), refusals
        assert len(confirmed) == len(people)
        for person_id, line_id in people:
            assert await _custom(admin, "person", person_id) == {"hobby": confirmed[person_id]}
            label = await admin.fetchval("SELECT label FROM t71.line WHERE id = $1", line_id)
            assert label == confirmed[person_id]
    finally:
        await admin.close()
