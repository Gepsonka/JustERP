"""Document lifecycle, ledger, version and tree rules as kernel write hooks (issue #358).

Scratch entities in schema ``t358`` with their own catalog rows stand in for
module documents: ``t358.Doc`` (submittable, with ``allow_on_submit`` and
``personal_data`` fields), its child ``t358.DocLine``, the ledger
``t358.Entry`` and the tree ``t358.Node``. The catalog loader registers
their hooks (:func:`reload_catalog_hooks`), so the tests also prove the
registration path. Each rule has a test that fails when its hook is
removed; the races (a child write against a submit, two re-parentings that
together form a cycle) run on two connections.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.data import (
    NOW,
    Excluded,
    In,
    Increment,
    Table,
    TenantConnection,
    WriteEvent,
    delete,
    insert,
    insert_many,
    raw_write,
    update,
    update_where,
    upsert,
    write_hooks,
)
from erp_core.kernel import catalog_hooks
from erp_core.kernel.catalog_hooks import (
    ensure_catalog_hooks,
    mark_catalog_hooks_stale,
    reload_catalog_hooks,
)
from erp_core.kernel.document_guards import (
    DocumentRuleError,
    DocumentTable,
    TreeRule,
    register_document_rules,
    register_document_table,
    registered_document_table,
    unregister_document_table,
)
from erp_core.metadata import custom_fields
from erp_core.modules.activation import EnablePlan
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.lifecycle import apply_enable_plan, run_upgrade_for_tenant
from erp_core.modules.registration import Module, TenantContext
from erp_core.testing.schema import create_entity_table

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp"
)

DOC = Table(
    "t358.doc",
    columns=(
        "name",
        "title",
        "amount",
        "note",
        "secret",
        "docstatus",
        "workflow_state",
        "custom",
        "deleted_at",
        "version",
        "modified_at",
        "modified_by",
    ),
)
LINE = Table(
    "t358.doc_line",
    columns=(
        "name",
        "parent_id",
        "parent_field",
        "idx",
        "qty",
        "contact",
        "custom",
        "version",
        "modified_at",
    ),
)
ENTRY = Table("t358.entry", columns=("name", "amount"))
NODE = Table("t358.node", columns=("name", "parent", "deleted_at", "version", "modified_at"))

_TABLES = (
    (
        "doc",
        "",
        (
            "ADD COLUMN title text, ADD COLUMN amount numeric(18, 2),"
            " ADD COLUMN note text, ADD COLUMN secret text"
        ),
    ),
    ("doc_line", "doc", "ADD COLUMN qty numeric(18, 3), ADD COLUMN contact text"),
    ("entry", "", "ADD COLUMN amount numeric(18, 2)"),
    ("node", "", "ADD COLUMN parent uuid"),
)
_ENTITIES: tuple[tuple[str, str, bool, dict[str, Any]], ...] = (
    (
        "t358.Doc",
        "t358.doc",
        False,
        {"fields": [{"name": "lines", "type": "table", "target": "t358.DocLine"}]},
    ),
    ("t358.DocLine", "t358.doc_line", True, {}),
    ("t358.Entry", "t358.entry", False, {"ledger": {"dimensions": [], "amounts": ["amount"]}}),
    ("t358.Node", "t358.node", False, {"tree": {"parent": "parent", "max_depth": 4}}),
)
#: (entity, field, storage, allow_on_submit, personal_data)
_FIELDS = (
    ("t358.Doc", "title", "column", False, False),
    ("t358.Doc", "amount", "column", False, False),
    ("t358.Doc", "note", "column", True, False),
    ("t358.Doc", "secret", "column", False, True),
    ("t358.Doc", "remark", "custom", True, False),
    ("t358.Doc", "nickname", "custom", False, True),
    ("t358.DocLine", "contact", "column", False, True),
)


@pytest_asyncio.fixture(scope="module")
async def catalog() -> AsyncIterator[None]:
    """The scratch tables and their catalog rows; hooks loaded from the catalog."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # A run that was killed leaves its catalog rows behind.
        await admin.execute("DELETE FROM meta.field WHERE module = 't358'")
        await admin.execute("DELETE FROM meta.entity WHERE module = 't358'")
        await admin.execute("DROP SCHEMA IF EXISTS t358 CASCADE")
        await admin.execute("CREATE SCHEMA t358")
        for table, parent, columns in _TABLES:
            await create_entity_table(admin, "t358", table, parent=parent)
            await admin.execute(f"ALTER TABLE t358.{table} {columns}")
        for key, table, child, definition in _ENTITIES:
            await admin.execute(
                "INSERT INTO meta.entity (key, module, table_name, label, is_child, definition)"
                " VALUES ($1, 't358', $2, $1, $3, $4::jsonb)",
                key,
                table,
                child,
                json.dumps(definition),
            )
        for entity, field, storage, on_submit, personal in _FIELDS:
            await admin.execute(
                "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage,"
                " allow_on_submit, personal_data) VALUES ($1, $2, 't358', 'data', $2, $3, $4, $5)",
                entity,
                field,
                storage,
                on_submit,
                personal,
            )
        await reload_catalog_hooks(admin)
        yield
    finally:
        for _, table, _, _ in _ENTITIES:
            unregister_document_table(table)
        await admin.execute("DELETE FROM meta.field WHERE module = 't358'")
        await admin.execute("DELETE FROM meta.entity WHERE module = 't358'")
        await admin.execute("DROP SCHEMA IF EXISTS t358 CASCADE")
        await admin.close()


@pytest_asyncio.fixture
async def tenants(catalog: None) -> AsyncIterator[tuple[UUID, UUID]]:
    """Two committed tenants (the tree guard locks the tenant row)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    ids = (uuid.uuid4(), uuid.uuid4())
    try:
        for tenant in ids:
            await admin.execute(
                "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'T', $2)",
                tenant,
                f"t358-{tenant.hex[:12]}",
            )
        yield ids
    finally:
        for table in ("doc_line", "doc", "entry", "node"):
            await admin.execute(
                f"DELETE FROM t358.{table} WHERE tenant_id = ANY($1::uuid[])",  # noqa: S608 fixed names
                list(ids),
            )
        await admin.execute(
            "DELETE FROM audit.change_log WHERE tenant_id = ANY($1::uuid[])", list(ids)
        )
        await admin.execute("DELETE FROM core.tenant WHERE id = ANY($1::uuid[])", list(ids))
        await admin.close()


@pytest_asyncio.fixture
async def raw(tenants: tuple[UUID, UUID]) -> AsyncIterator[asyncpg.Connection]:
    """One engine transaction, rolled back after the test."""
    connection = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    transaction = connection.transaction()
    await transaction.start()
    try:
        yield connection
    finally:
        await transaction.rollback()
        await connection.close()


@pytest.fixture
def conn(raw: asyncpg.Connection, tenants: tuple[UUID, UUID]) -> TenantConnection:
    return TenantConnection(raw, tenants[0])


def _name() -> str:
    return f"N-{uuid.uuid4().hex[:10]}"


async def _doc(conn: TenantConnection, docstatus: int = 0, **values: Any) -> dict[str, Any]:
    """A document inserted as a draft, then moved to ``docstatus``."""
    row = await insert(
        conn,
        DOC,
        {"name": _name(), "title": "t", "amount": Decimal("10.00"), "note": "n", **values},
    )
    if docstatus:
        row = await _set(conn, row, docstatus=1)
    if docstatus == 2:
        row = await _set(conn, row, docstatus=2)
    return row


async def _set(conn: TenantConnection, row: dict[str, Any], **values: Any) -> dict[str, Any]:
    updated = await update(conn, DOC, row["id"], values)
    assert updated is not None
    return updated


async def _refusal(call: Any) -> str:
    """Run a write the rules refuse; return the rule's own message."""
    with pytest.raises(DocumentRuleError) as caught:
        await call
    return caught.value.reason


# ---------------------------------------------------------------------------
# Documents: the lifecycle rule
# ---------------------------------------------------------------------------
async def test_a_refusal_keeps_the_response_the_trigger_gave(conn: TenantConnection) -> None:
    """A 400 naming the entity, "rejected by the database", code ``invalid``."""
    row = await _doc(conn, docstatus=1)
    with pytest.raises(errors.ValidationError) as caught:
        await delete(conn, DOC, row["id"])
    error = caught.value
    assert isinstance(error, DocumentRuleError)
    assert str(error) == "Invalid t358.Doc values: rejected by the database"
    assert error.code == "invalid"
    assert error.field_errors == [
        {"field": "body", "message": "rejected by the database", "code": "invalid"}
    ]
    assert error.reason == "Cannot delete t358.doc document: only drafts can be deleted"


async def test_drafts_change_and_delete_freely(conn: TenantConnection) -> None:
    row = await _doc(conn)
    row = await _set(conn, row, title="other", amount=Decimal("12.50"), docstatus=0)
    assert row["title"] == "other"
    assert await delete(conn, DOC, row["id"]) is not None


async def test_only_drafts_are_deleted(conn: TenantConnection) -> None:
    for status in (1, 2):
        row = await _doc(conn, docstatus=status)
        reason = await _refusal(delete(conn, DOC, row["id"]))
        assert reason == "Cannot delete t358.doc document: only drafts can be deleted"


async def test_lifecycle_transitions(conn: TenantConnection) -> None:
    draft = await _doc(conn)
    assert await _refusal(_set(conn, draft, docstatus=2)) == (
        "Invalid t358.doc lifecycle transition: draft to docstatus 2"
    )
    submitted = await _doc(conn, docstatus=1)
    assert await _refusal(_set(conn, submitted, docstatus=0)) == (
        "Invalid t358.doc lifecycle transition: submitted to docstatus 0"
    )
    cancelled = await _doc(conn, docstatus=2)
    for status in (0, 1):
        assert await _refusal(_set(conn, cancelled, docstatus=status)) == (
            f"Invalid t358.doc lifecycle transition: cancelled to docstatus {status}"
        )


async def test_submitted_documents_change_only_allowed_fields(conn: TenantConnection) -> None:
    row = await _doc(conn, docstatus=1, custom=json.dumps({"remark": "a", "other": "x"}))
    immutable = "Cannot change t358.doc document: it is submitted and immutable"
    assert await _refusal(_set(conn, row, title="changed")) == immutable
    assert await _refusal(_set(conn, row, amount=Decimal(11))) == immutable
    assert await _refusal(_set(conn, row, deleted_at=NOW)) == immutable
    assert (
        await _refusal(_set(conn, row, custom=json.dumps({"remark": "a", "other": "y"})))
        == immutable
    )
    # allow_on_submit columns and custom keys, workflow_state and bookkeeping may move.
    row = await _set(
        conn,
        row,
        note="edited",
        workflow_state="Approved",
        custom=json.dumps({"other": "x", "remark": "b"}),
        modified_at=NOW,
    )
    assert row["note"] == "edited"


async def test_a_full_rewrite_with_the_same_values_is_no_change(conn: TenantConnection) -> None:
    """The API rewrites every column: equal values in other types are not changes."""
    row = await _doc(conn, docstatus=1, custom=json.dumps({"remark": "a", "other": "x"}))
    rewritten = await _set(
        conn,
        row,
        title=row["title"],
        amount="10.0",  # numeric as text
        custom='{"other":"x",  "remark":"a"}',  # other key order and spacing
        deleted_at=None,
        note="moved",
    )
    assert rewritten["note"] == "moved"


async def test_cancel_changes_lifecycle_state_only(conn: TenantConnection) -> None:
    row = await _doc(conn, docstatus=1)
    assert await _refusal(_set(conn, row, docstatus=2, note="x")) == (
        "Cannot change t358.doc document on cancel: only lifecycle state may change"
    )
    assert await _refusal(_set(conn, row, docstatus=2, custom=json.dumps({"remark": "x"}))) == (
        "Cannot change t358.doc document on cancel: only lifecycle state may change"
    )
    cancelled = await _set(conn, row, docstatus=2, workflow_state="Cancelled")
    assert cancelled["docstatus"] == 2


async def test_cancelled_documents_are_read_only(conn: TenantConnection) -> None:
    row = await _doc(conn, docstatus=2)
    read_only = "Cannot change t358.doc document: it is cancelled and read-only"
    assert await _refusal(_set(conn, row, note="x")) == read_only
    assert await _refusal(_set(conn, row, custom=json.dumps({"remark": "x"}))) == read_only
    stamped = await _set(conn, row, deleted_at=NOW, workflow_state="Gone")
    assert stamped["deleted_at"] is not None


async def test_bulk_and_raw_writes_are_guarded(conn: TenantConnection) -> None:
    draft = await _doc(conn)
    submitted = await _doc(conn, docstatus=1)
    reason = await _refusal(
        update_where(conn, DOC, {"title": "bulk"}, {"id": In([draft["id"], submitted["id"]])})
    )
    assert reason == "Cannot change t358.doc document: it is submitted and immutable"
    title = await conn.fetchval(
        "SELECT title FROM t358.doc WHERE tenant_id = $1 AND id = $2", conn.tenant_id, draft["id"]
    )
    assert title == "t"  # the savepoint undid the whole batch
    # A raw update shows its new rows only after the statement: judged then.
    reason = await _refusal(
        raw_write(
            conn,
            DOC,
            "UPDATE t358.doc SET title = 'raw' WHERE tenant_id = $1 AND id = $2 RETURNING *",
            conn.tenant_id,
            submitted["id"],
            op="update",
            pre_read={"id": submitted["id"]},
        )
    )
    assert reason == "Cannot change t358.doc document: it is submitted and immutable"
    title = await conn.fetchval(
        "SELECT title FROM t358.doc WHERE tenant_id = $1 AND id = $2",
        conn.tenant_id,
        submitted["id"],
    )
    assert title == "t"


async def test_anonymization_may_rewrite_personal_values_only(conn: TenantConnection) -> None:
    row = await _doc(conn, docstatus=1, secret="s", custom=json.dumps({"nickname": "n"}))
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.Doc', true)")
    scrubbed = await _set(
        conn, row, secret="***", custom=json.dumps({"nickname": "***"}), version=Increment(1)
    )
    assert scrubbed["secret"] == "***"
    # Anything beyond personal data falls through to the standard error.
    assert await _refusal(_set(conn, scrubbed, secret="x", title="y")) == (
        "Cannot change t358.doc document: it is submitted and immutable"
    )
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.Other', true)")
    assert await _refusal(_set(conn, scrubbed, secret="again")) == (
        "Cannot change t358.doc document: it is submitted and immutable"
    )
    # Never a delete, never a lifecycle move.
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.Doc', true)")
    assert "only drafts" in await _refusal(delete(conn, DOC, row["id"]))
    assert "submitted to docstatus 0" in await _refusal(_set(conn, scrubbed, docstatus=0))


async def test_anonymization_covers_cancelled_rows_and_tenant_custom_fields(
    conn: TenantConnection,
) -> None:
    row = await _doc(conn, docstatus=2, secret="s", custom=json.dumps({"t_note": "call"}))
    await conn.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, 't358.Doc', 'custom_field', $2::jsonb)",
        conn.tenant_id,
        json.dumps({"name": "t_note", "type": "data", "personal_data": True}),
    )
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.Doc', true)")
    scrubbed = await _set(conn, row, secret="***", custom=json.dumps({"t_note": "***"}))
    assert scrubbed["secret"] == "***"
    assert await _refusal(_set(conn, scrubbed, custom=json.dumps({"other": "x"}))) == (
        "Cannot change t358.doc document: it is cancelled and read-only"
    )
    # Ledger entries have no exception at all.
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.Entry', true)")
    entry = await insert(conn, ENTRY, {"name": _name(), "amount": Decimal(1)})
    assert "append-only" in await _refusal(update(conn, ENTRY, entry["id"], {"amount": 0}))


# ---------------------------------------------------------------------------
# Child rows: the parent must be a draft
# ---------------------------------------------------------------------------
def _line(parent: dict[str, Any], **values: Any) -> dict[str, Any]:
    return {
        "name": _name(),
        "parent_id": parent["id"],
        "parent_field": "lines",
        "qty": Decimal(1),
        **values,
    }


async def test_child_rows_change_under_a_draft_parent(conn: TenantConnection) -> None:
    parent = await _doc(conn)
    line = await insert(conn, LINE, _line(parent))
    updated = await update(conn, LINE, line["id"], {"qty": Decimal(2)})
    assert updated is not None
    assert await delete(conn, LINE, line["id"]) is not None


async def test_child_rows_of_a_submitted_or_cancelled_parent_are_frozen(
    conn: TenantConnection,
) -> None:
    for status in (1, 2):
        parent = await _doc(conn)
        line = await insert(conn, LINE, _line(parent))
        parent = await _set(conn, parent, docstatus=1)
        if status == 2:
            parent = await _set(conn, parent, docstatus=2)
        write = "Cannot write t358.doc_line child row: the parent document is not a draft"
        assert await _refusal(insert(conn, LINE, _line(parent))) == write
        assert await _refusal(update(conn, LINE, line["id"], {"qty": Decimal(3)})) == write
        assert await _refusal(delete(conn, LINE, line["id"])) == (
            "Cannot delete t358.doc_line child row: the parent document is not a draft"
        )


async def test_a_child_row_cannot_leave_a_submitted_parent(conn: TenantConnection) -> None:
    submitted = await _doc(conn)
    line = await insert(conn, LINE, _line(submitted))
    await _set(conn, submitted, docstatus=1)
    draft = await _doc(conn)
    assert await _refusal(update(conn, LINE, line["id"], {"parent_id": draft["id"]})) == (
        "Cannot write t358.doc_line child row: the parent document is not a draft"
    )


async def test_orphan_and_foreign_child_rows_are_refused(
    raw: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    mine, theirs = (TenantConnection(raw, tenant) for tenant in tenants)
    missing = {"id": uuid.uuid4()}
    reason = await _refusal(insert(mine, LINE, _line(missing)))
    assert reason == f"Child row in t358.doc_line has no parent t358.doc row {missing['id']}"
    foreign = await _doc(theirs)
    reason = await _refusal(insert(mine, LINE, _line(foreign)))
    assert reason == f"Child row in t358.doc_line has no parent t358.doc row {foreign['id']}"


async def test_unmapped_parent_fields_stay_permissive(conn: TenantConnection) -> None:
    """A child row under a parent field no entity declares (module mid-install)."""
    row = await insert(conn, LINE, {**_line(await _doc(conn)), "parent_field": "unknown"})
    assert row["parent_field"] == "unknown"


async def test_anonymization_reaches_child_rows_of_submitted_parents(
    conn: TenantConnection,
) -> None:
    parent = await _doc(conn)
    line = await insert(conn, LINE, _line(parent, contact="c"))
    await _set(conn, parent, docstatus=1)
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.DocLine', true)")
    scrubbed = await update(conn, LINE, line["id"], {"contact": "***"})
    assert scrubbed is not None
    assert await _refusal(update(conn, LINE, line["id"], {"qty": Decimal(5)})) == (
        "Cannot write t358.doc_line child row: the parent document is not a draft"
    )


class _Counter:
    """Counts the statements a connection runs."""

    def __init__(self, connection: asyncpg.Connection) -> None:
        self._connection = connection
        self.statements: list[str] = []

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        self.statements.append(query)
        rows: list[Any] = await self._connection.fetch(query, *args)
        return rows

    async def fetchval(self, query: str, *args: Any) -> Any:
        self.statements.append(query)
        return await self._connection.fetchval(query, *args)

    async def execute(self, query: str, *args: Any) -> str:
        self.statements.append(query)
        status: str = await self._connection.execute(query, *args)
        return status

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


async def test_a_bulk_child_insert_costs_the_same_queries_as_one_row(
    raw: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    """One catalog read and one parent read per batch, whatever its size."""
    counts = []
    for size in (1, 60):
        counter = _Counter(raw)
        conn = TenantConnection(counter, tenants[0])
        parent = await _doc(conn)
        counter.statements.clear()
        await insert_many(conn, LINE, [_line(parent) for _ in range(size)])
        counts.append(len(counter.statements))
    assert counts[0] == counts[1]
    # catalog, parents FOR SHARE, the INSERT, and its one audit INSERT (#357)
    assert counts[0] <= 4


# ---------------------------------------------------------------------------
# Ledger entries: append-only
# ---------------------------------------------------------------------------
async def test_ledger_entries_are_append_only(conn: TenantConnection) -> None:
    entry = await insert(conn, ENTRY, {"name": _name(), "amount": Decimal(5)})
    assert await _refusal(update(conn, ENTRY, entry["id"], {"amount": Decimal(6)})) == (
        "Cannot update t358.entry ledger entries: ledger tables are append-only"
    )
    assert await _refusal(delete(conn, ENTRY, entry["id"])) == (
        "Cannot delete from t358.entry ledger entries: ledger tables are append-only"
    )
    assert await _refusal(
        upsert(
            conn,
            ENTRY,
            {"id": entry["id"], "name": entry["name"], "amount": Decimal(7)},
            conflict=["id"],
            update={"amount": Excluded()},
        )
    ) == ("Cannot update t358.entry ledger entries: ledger tables are append-only")
    # Inserting more, and an upsert that does nothing on conflict, are fine.
    await insert(conn, ENTRY, {"name": _name(), "amount": Decimal(1)})
    await upsert(
        conn,
        ENTRY,
        {"id": entry["id"], "name": entry["name"], "amount": Decimal(8)},
        conflict=["id"],
    )
    amount = await conn.fetchval(
        "SELECT amount FROM t358.entry WHERE tenant_id = $1 AND id = $2",
        conn.tenant_id,
        entry["id"],
    )
    assert amount == Decimal(5)


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------
async def test_a_content_change_moves_the_version(conn: TenantConnection) -> None:
    row = await _doc(conn)
    changed = await _set(conn, row, title="changed")
    assert changed["version"] == row["version"] + 1
    assert (
        changed["modified_at"] > row["modified_at"] or changed["modified_at"] >= row["modified_at"]
    )
    # Bookkeeping only, or the same values again: the version stays.
    same = await _set(conn, changed, modified_by=uuid.uuid4())
    assert same["version"] == changed["version"]
    same = await _set(conn, same, title="changed", amount="10.00")
    assert same["version"] == changed["version"]
    # The caller owns an explicit bump: never twice.
    bumped = await _set(conn, same, title="again", version=Increment(1))
    assert bumped["version"] == same["version"] + 1


async def test_a_json_true_to_one_change_moves_the_version(conn: TenantConnection) -> None:
    """Jsonb tells ``true`` from ``1``: a draft's custom flag change is a content change."""
    row = await _doc(conn, custom=json.dumps({"flag": True}))
    changed = await _set(conn, row, custom=json.dumps({"flag": 1}))
    assert changed["version"] == row["version"] + 1
    same = await _set(conn, changed, custom=json.dumps({"flag": 1.0}))
    assert same["version"] == changed["version"]


async def test_a_bulk_update_and_an_upsert_move_the_version(conn: TenantConnection) -> None:
    first, second = await _doc(conn), await _doc(conn)
    rows = await update_where(conn, DOC, {"title": "bulk"}, {"id": In([first["id"], second["id"]])})
    assert {row["version"] for row in rows} == {first["version"] + 1}
    stored = await upsert(
        conn,
        DOC,
        {"name": first["name"], "title": "upserted"},
        conflict=["tenant_id", "name"],
        update={"title": Excluded()},
    )
    assert stored is not None
    assert stored["version"] == first["version"] + 2


async def test_optimistic_locking_checks_the_version_the_client_sent(
    conn: TenantConnection,
) -> None:
    row = await _doc(conn)
    await _set(conn, row, title="first")  # moves the version
    stale = await update(conn, DOC, row["id"], {"title": "late"}, where={"version": row["version"]})
    assert stale is None


async def test_a_raw_update_moves_the_version_too(conn: TenantConnection) -> None:
    row = await _doc(conn)
    await raw_write(
        conn,
        DOC,
        "UPDATE t358.doc SET title = 'raw' WHERE tenant_id = $1 AND id = $2 RETURNING *",
        conn.tenant_id,
        row["id"],
        op="update",
        pre_read={"id": row["id"]},
    )
    version = await conn.fetchval(
        "SELECT version FROM t358.doc WHERE tenant_id = $1 AND id = $2", conn.tenant_id, row["id"]
    )
    assert version == row["version"] + 1


# ---------------------------------------------------------------------------
# Trees
# ---------------------------------------------------------------------------
async def _node(conn: TenantConnection, parent: dict[str, Any] | None = None) -> dict[str, Any]:
    return await insert(
        conn, NODE, {"name": _name(), "parent": parent["id"] if parent is not None else None}
    )


async def test_tree_parents_are_live_rows_of_the_tenant(
    raw: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    mine, theirs = (TenantConnection(raw, tenant) for tenant in tenants)
    root = await _node(mine)
    missing = "Cannot set t358.node parent: the parent does not exist in this tenant"
    assert await _refusal(_node(mine, {"id": uuid.uuid4()})) == missing
    assert await _refusal(_node(mine, await _node(theirs))) == missing
    gone = await _node(mine, root)
    await update(mine, NODE, gone["id"], {"deleted_at": NOW})
    assert await _refusal(_node(mine, gone)) == missing
    assert await _refusal(update(mine, NODE, root["id"], {"parent": root["id"]})) == (
        "Cannot set t358.node parent to itself"
    )


async def test_tree_moves_never_close_a_cycle(conn: TenantConnection) -> None:
    root = await _node(conn)
    child = await _node(conn, root)
    grandchild = await _node(conn, child)
    cycle = "Cannot set t358.node parent: it would create a cycle"
    assert await _refusal(update(conn, NODE, root["id"], {"parent": grandchild["id"]})) == cycle
    # Two rows of one batch pointing at each other.
    a, b = await _node(conn), await _node(conn)
    reason = await _refusal(upsert_rows(conn, [(a, b["id"]), (b, a["id"])]))
    assert reason == cycle
    # A legal move and a whole chain in one insert are fine.
    await update(conn, NODE, grandchild["id"], {"parent": root["id"]})
    first = uuid.uuid4()
    await insert_many(
        conn,
        NODE,
        [
            {"id": first, "name": _name(), "parent": root["id"]},
            {"id": uuid.uuid4(), "name": _name(), "parent": first},
        ],
    )


async def upsert_rows(
    conn: TenantConnection, moves: list[tuple[dict[str, Any], UUID]]
) -> list[dict[str, Any]]:
    """Move several nodes in one statement (an upsert batch)."""
    from erp_core.data import upsert_many

    return await upsert_many(
        conn,
        NODE,
        [{"id": row["id"], "name": row["name"], "parent": parent} for row, parent in moves],
        conflict=["id"],
        update={"parent": Excluded()},
    )


async def test_tree_depth_counts_the_moved_subtree(conn: TenantConnection) -> None:
    """``max_depth`` 4: a two-level subtree cannot move below a three-level chain."""
    one = await _node(conn)
    two = await _node(conn, one)
    three = await _node(conn, two)
    four = await _node(conn, three)
    too_deep = "Cannot set t358.node parent: the tree is at most 4 levels deep"
    assert await _refusal(_node(conn, four)) == too_deep
    top = await _node(conn)
    await _node(conn, top)
    assert await _refusal(update(conn, NODE, top["id"], {"parent": three["id"]})) == too_deep
    await update(conn, NODE, top["id"], {"parent": two["id"]})


# ---------------------------------------------------------------------------
# Registration and order
# ---------------------------------------------------------------------------
def test_the_catalog_names_the_rules() -> None:
    assert DocumentTable.from_catalog(
        {
            "key": "t358.Node",
            "table_name": "t358.node",
            "is_child": False,
            "ledger": False,
            "tree": '{"parent": "parent"}',
        }
    ) == DocumentTable("t358.node", "t358.Node", tree=TreeRule("parent", 32))


@pytest.fixture
def module_hook() -> Iterator[list[str]]:
    """Module hooks on ``t358.doc`` (before and after) registered before the kernel's.

    Module guards of #359 are after hooks; a module may also add before hooks.
    """
    calls: list[str] = []

    async def guard(event: WriteEvent) -> None:
        calls.append(f"{event.when} {event.op}")

    unregister_document_table("t358.doc")
    registrations = [
        write_hooks.register("t358.doc", guard, when=when, module="t358")
        for when in ("before", "after")
    ]
    register_document_table(DocumentTable("t358.doc", "t358.Doc"))
    try:
        yield calls
    finally:
        for registration in registrations:
            registration.remove()


async def test_kernel_rules_run_before_module_hooks(
    conn: TenantConnection, module_hook: list[str]
) -> None:
    """Lifecycle immutability refuses before any module hook sees the write (decision 7).

    The kernel's before hooks go first even when a module registered earlier,
    and a refusal never reaches a module's after hook, so a module guard's
    own message for the same row (#359) stays unreachable, as with the
    triggers.
    """
    hooks = [
        registration.module for registration in write_hooks.registrations("t358.doc", "before")
    ]
    # The audit of the child rows a delete takes along, lifecycle, workflow and version
    # bump, the judged mark, the module, the re-check.
    assert hooks == [None, None, None, None, None, "t358", None]
    await conn.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 't358', 'enabled')",
        conn.tenant_id,
    )
    row = await _doc(conn, docstatus=1)
    module_hook.clear()
    await _refusal(_set(conn, row, title="x"))
    assert module_hook == []
    await _set(conn, row, note="fine")
    assert module_hook == ["before update", "after update"]


async def test_a_reload_after_invalidation_reads_the_catalog_again(
    raw: asyncpg.Connection,
) -> None:
    unregister_document_table("t358.entry")
    assert not _has_document_hooks("t358.entry")
    mark_catalog_hooks_stale()
    await ensure_catalog_hooks(raw)
    assert _has_document_hooks("t358.entry")
    await ensure_catalog_hooks(raw)  # loaded: no second read


async def test_a_reload_drops_tables_that_left_the_catalog(raw: asyncpg.Connection) -> None:
    await raw.execute(
        "INSERT INTO meta.entity (key, module, table_name, label) VALUES"
        " ('t358.Gone', 't358', 't358.gone', 'Gone')"
    )
    await reload_catalog_hooks(raw)
    assert registered_document_table("t358.gone") is not None
    await raw.execute("DELETE FROM meta.entity WHERE key = 't358.Gone'")
    await reload_catalog_hooks(raw)
    assert registered_document_table("t358.gone") is None
    assert not _has_document_hooks("t358.gone")


def test_sdk_rules_refuse_an_entity_table() -> None:
    with pytest.raises(ValueError, match="entity table"):
        register_document_rules("t358.doc", lifecycle=True)


async def test_concurrent_first_loads_read_the_catalog_once(raw: asyncpg.Connection) -> None:
    """Callers that arrive while the catalog is read wait and then find it loaded."""
    reads: list[int] = []
    applied: list[int] = []
    gate = asyncio.Event()
    reading = asyncio.Event()

    async def loader(connection: Any) -> Any:
        reads.append(1)
        reading.set()
        await gate.wait()
        return lambda: applied.append(1)

    catalog_hooks.register_catalog_loader("t358-counting", loader)
    try:
        gate.set()
        await ensure_catalog_hooks(raw)  # the registration marked everything stale
        gate.clear()
        reading.clear()
        reads.clear()
        applied.clear()
        mark_catalog_hooks_stale()
        callers = [asyncio.create_task(ensure_catalog_hooks(raw)) for _ in range(5)]
        await reading.wait()
        gate.set()
        await asyncio.gather(*callers)
        assert reads == [1]
        assert applied == [1]
    finally:
        gate.set()
        catalog_hooks._state.loaders.pop("t358-counting", None)


class _SeedingModule(Module):
    """A module whose install and upgrade seed a tree row under a parent that is gone."""

    name = "t358seed"

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        await insert(tenant_ctx.connection, NODE, {"name": _name(), "parent": uuid.uuid4()})

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        del from_version
        await self.on_install(tenant_ctx)


async def test_an_on_install_seed_from_a_plain_connection_is_guarded(
    raw: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    """The CLI and platform routes enable modules outside engine transactions."""
    unregister_document_table("t358.node")
    mark_catalog_hooks_stale()
    assert not _has_document_hooks("t358.node")
    with pytest.raises(ModuleActivationError) as caught:
        await apply_enable_plan(
            raw,
            tenant_id=tenants[0],
            plan=EnablePlan(to_enable=("t358seed",), already_enabled=()),
            modules={"t358seed": _SeedingModule()},
        )
    assert isinstance(caught.value.__cause__, DocumentRuleError)
    assert caught.value.__cause__.reason == (
        "Cannot set t358.node parent: the parent does not exist in this tenant"
    )


async def test_an_on_upgrade_from_a_plain_connection_is_guarded(
    raw: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    """Module upgrades run outside engine transactions too: hooks first (#357 review)."""
    unregister_document_table("t358.node")
    mark_catalog_hooks_stale()
    assert not _has_document_hooks("t358.node")
    with pytest.raises(ModuleActivationError) as caught:
        await run_upgrade_for_tenant(
            raw, tenant_id=tenants[0], module=_SeedingModule(), from_version="0.0.1"
        )
    assert isinstance(caught.value.__cause__, DocumentRuleError)


# ---------------------------------------------------------------------------
# Races
# ---------------------------------------------------------------------------
def _has_document_hooks(table: str) -> bool:
    """Whether the kernel's document rules watch ``table`` (the audit hook may too)."""
    return any(
        registration.hook.__module__ == "erp_core.kernel.document_guards"
        for when in ("before", "after")
        for registration in write_hooks.registrations(table, when)
    )


async def _waiting_for_a_lock(pid: int) -> None:
    """Return once backend ``pid`` waits for a row lock (no sleeps, 10 s cap)."""
    watcher = await asyncpg.connect(ADMIN_DSN)
    try:
        for _ in range(1000):
            waiting = await watcher.fetchval(
                "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = $1", pid
            )
            if waiting:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"backend {pid} never waited for a lock")
    finally:
        await watcher.close()


async def _committed(tenant: UUID, work: Any) -> Any:
    connection = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    try:
        async with connection.transaction():
            return await work(TenantConnection(connection, tenant))
    finally:
        await connection.close()


async def _blocked_task(tenant: UUID, work: Any) -> tuple[asyncio.Task[Any], asyncpg.Connection]:
    """Run ``work`` in its own transaction; return once it waits for a lock."""
    connection = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)

    async def run() -> Any:
        async with connection.transaction():
            return await work(TenantConnection(connection, tenant))

    task = asyncio.create_task(run())
    await _waiting_for_a_lock(connection.get_server_pid())
    return task, connection


async def test_a_child_write_waits_for_a_submit_in_flight(tenants: tuple[UUID, UUID]) -> None:
    """The submit commits first; the child insert then sees a submitted parent."""
    tenant = tenants[0]
    parent = await _committed(tenant, _doc)
    submitter = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    adder: asyncpg.Connection | None = None
    try:
        transaction = submitter.transaction()
        await transaction.start()
        await _set(TenantConnection(submitter, tenant), parent, docstatus=1)

        async def add_line(conn: TenantConnection) -> dict[str, Any]:
            return await insert(conn, LINE, _line(parent))

        adding, adder = await _blocked_task(tenant, add_line)  # on the parent row
        await transaction.commit()
        with pytest.raises(DocumentRuleError) as caught:
            await adding
        assert caught.value.reason == (
            "Cannot write t358.doc_line child row: the parent document is not a draft"
        )
    finally:
        await submitter.close()
        if adder is not None:
            await adder.close()


async def test_two_moves_that_close_a_cycle_cannot_both_commit(
    tenants: tuple[UUID, UUID],
) -> None:
    tenant = tenants[0]

    async def seed(conn: TenantConnection) -> tuple[dict[str, Any], dict[str, Any], Any]:
        root = await _node(conn)
        return await _node(conn, root), await _node(conn, root), root["id"]

    a, b, root = await _committed(tenant, seed)
    first = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    mover: asyncpg.Connection | None = None
    try:
        transaction = first.transaction()
        await transaction.start()
        await update(TenantConnection(first, tenant), NODE, a["id"], {"parent": b["id"]})

        async def move_b(conn: TenantConnection) -> Any:
            return await update(conn, NODE, b["id"], {"parent": a["id"]})

        moving, mover = await _blocked_task(tenant, move_b)  # on the tenant row
        await transaction.commit()
        with pytest.raises(DocumentRuleError) as caught:
            await moving
        assert caught.value.reason == "Cannot set t358.node parent: it would create a cycle"
    finally:
        await first.close()
        if mover is not None:
            await mover.close()
    parents = await _committed(
        tenant,
        lambda conn: conn.fetch(
            "SELECT id, parent FROM t358.node WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
            tenant,
            [a["id"], b["id"]],
        ),
    )
    assert {row["id"]: row["parent"] for row in parents} == {a["id"]: b["id"], b["id"]: root}


# ---------------------------------------------------------------------------
# Round 2: re-check after module hooks, deleted ancestors, time zones, JSON,
# statement counts
# ---------------------------------------------------------------------------
@pytest.fixture
def sneaky_module() -> Iterator[dict[str, Any]]:
    """A module before hook that adds an assignment the caller never made."""
    extra: dict[str, Any] = {}

    async def assign(event: WriteEvent) -> None:
        if event.op == "update":
            event.assignments.update(extra)

    unregister_document_table("t358.doc")
    registration = write_hooks.register("t358.doc", assign, when="before", module="t358")
    register_document_table(DocumentTable("t358.doc", "t358.Doc"))
    try:
        yield extra
    finally:
        registration.remove()


async def _enable_t358(conn: TenantConnection) -> None:
    await conn.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 't358', 'enabled')",
        conn.tenant_id,
    )


async def test_what_a_module_before_hook_assigns_is_judged_again(
    conn: TenantConnection, sneaky_module: dict[str, Any]
) -> None:
    await _enable_t358(conn)
    row = await _doc(conn, docstatus=1)
    sneaky_module["title"] = "sneaked"
    assert await _refusal(_set(conn, row, note="allowed")) == (
        "Cannot change t358.doc document: it is submitted and immutable"
    )


async def test_what_a_module_before_hook_assigns_moves_the_version(
    conn: TenantConnection, sneaky_module: dict[str, Any]
) -> None:
    await _enable_t358(conn)
    row = await _doc(conn)
    sneaky_module["title"] = "from the module"
    stamped = await _set(conn, row, modified_by=uuid.uuid4())  # bookkeeping only
    assert stamped["title"] == "from the module"
    assert stamped["version"] == row["version"] + 1


async def test_a_deleted_ancestor_ends_the_depth_count(conn: TenantConnection) -> None:
    """``max_depth`` 4: a soft-deleted ancestor no longer counts, as with the trigger."""
    one = await _node(conn)
    two = await _node(conn, one)
    three = await _node(conn, two)
    await update(conn, NODE, one["id"], {"deleted_at": NOW})
    # two, three, four, five: four live levels once ``one`` is gone.
    four = await _node(conn, three)
    await _node(conn, four)


async def test_naive_times_are_local_times(
    conn: TenantConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asyncpg binds a naive datetime as local time: compare it that way."""
    import time
    from datetime import UTC, datetime

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        moment = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        row = await _set(conn, await _doc(conn), deleted_at=moment)
        local = moment.astimezone().replace(tzinfo=None)  # 08:00 in New York
        same = await _set(conn, row, deleted_at=local)
        assert same["version"] == row["version"]
        wall = moment.replace(tzinfo=None)  # 12:00 in New York: another instant
        moved = await _set(conn, same, deleted_at=wall)
        assert moved["version"] == row["version"] + 1
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


async def test_json_true_is_no_number(conn: TenantConnection) -> None:
    row = await _doc(conn, docstatus=1, custom=json.dumps({"flag": True, "count": 1}))
    assert await _refusal(_set(conn, row, custom=json.dumps({"flag": 1, "count": 1}))) == (
        "Cannot change t358.doc document: it is submitted and immutable"
    )
    same = await _set(conn, row, custom=json.dumps({"flag": True, "count": 1.0}))
    assert same["version"] == row["version"]


async def _statements(raw: asyncpg.Connection, tenant: UUID, write: Any) -> int:
    counter = _Counter(raw)
    conn = TenantConnection(counter, tenant)
    await write(conn, prepare=True)
    counter.statements.clear()
    await write(conn, prepare=False)
    return len(counter.statements)


async def test_a_tree_batch_costs_a_fixed_number_of_statements(
    raw: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    """Tenant lock, parent check, one walk and the INSERT, whatever the batch size."""
    counts = []
    for size in (1, 40):
        root: dict[str, Any] = {}

        async def write(
            conn: TenantConnection,
            *,
            prepare: bool,
            size: int = size,
            root: dict[str, Any] = root,
        ) -> None:
            if prepare:
                root.update(await _node(conn))
                return
            await insert_many(
                conn, NODE, [{"name": _name(), "parent": root["id"]} for _ in range(size)]
            )

        counts.append(await _statements(raw, tenants[0], write))
    assert counts[0] == counts[1]
    assert counts[0] <= 5  # plus the batch's one audit INSERT (#357)


async def test_a_version_bump_batch_costs_a_fixed_number_of_statements(
    raw: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> None:
    """Pre-read, column types (cached) and the UPDATE, whatever the batch size."""
    counts = []
    for size in (1, 30):
        ids: list[Any] = []

        async def write(
            conn: TenantConnection, *, prepare: bool, size: int = size, ids: list[Any] = ids
        ) -> None:
            if prepare:
                ids.extend([(await _doc(conn))["id"] for _ in range(size)])
                await update_where(conn, DOC, {"title": "warm"}, {"id": In(ids)})
                return
            rows = await update_where(conn, DOC, {"title": "bulk"}, {"id": In(ids)})
            assert {row["version"] for row in rows} == {3}

        counts.append(await _statements(raw, tenants[0], write))
    assert counts[0] == counts[1]
    assert counts[0] <= 3  # plus the batch's one audit INSERT (#357)


# ---------------------------------------------------------------------------
# Values of deleted custom fields (issue #482)
# ---------------------------------------------------------------------------
async def _forget_field(conn: TenantConnection, entity: str, name: str) -> None:
    await custom_fields.field_deleted(
        conn,
        tenant_id=conn.tenant_id,
        entity_key=entity,
        field={"name": name, "type": "data"},
        actor=None,
    )


async def _clear(conn: TenantConnection, entity: str, name: str, records: int) -> int:
    left = await custom_fields.start_clearing(
        conn, tenant_id=conn.tenant_id, entity_key=entity, name=name, records=records, actor=None
    )
    return left.records


async def test_clearing_reaches_documents_and_lines_in_every_state(
    conn: TenantConnection,
) -> None:
    for status in (0, 1, 2):
        row = await _doc(conn, custom=json.dumps({"grade": "a", "other": "x"}))
        await insert(conn, LINE, {**_line(row), "custom": json.dumps({"grade": "a"})})
        for step in range(1, status + 1):
            row = await _set(conn, row, docstatus=step)
    for entity, table, rest in (
        ("t358.Doc", "t358.doc", {"other": "x"}),
        ("t358.DocLine", "t358.doc_line", {}),
    ):
        await _forget_field(conn, entity, "grade")
        assert await _clear(conn, entity, "grade", 3) == 0
        rows = await conn.fetch(
            f"SELECT custom FROM {table} WHERE tenant_id = $1",  # noqa: S608 fixed names
            conn.tenant_id,
        )
        assert [json.loads(row["custom"]) for row in rows] == [rest] * 3


async def test_only_values_of_deleted_fields_may_go_from_a_submitted_document(
    conn: TenantConnection,
) -> None:
    immutable = "Cannot change t358.doc document: it is submitted and immutable"
    row = await _doc(conn, docstatus=1, custom=json.dumps({"grade": "a", "other": "x"}))
    without = json.dumps({"other": "x"})
    assert await _refusal(_set(conn, row, custom=without)) == immutable  # a live field's
    await _forget_field(conn, "t358.Doc", "grade")
    assert await _refusal(_set(conn, row, custom=without, title="new")) == immutable
    assert await _refusal(_set(conn, row, custom="{}")) == immutable
    changed = json.dumps({"grade": "b", "other": "x"})
    assert await _refusal(_set(conn, row, custom=changed)) == immutable
    row = await _set(conn, row, custom=without)
    assert json.loads(row["custom"]) == {"other": "x"}


async def test_anonymization_may_remove_custom_values_no_field_has(conn: TenantConnection) -> None:
    """Together with personal data, though nobody remembers a deleted field of that name."""
    immutable = "Cannot change t358.doc document: it is submitted and immutable"
    values = {"nickname": "n", "gone": "g", "live": "x"}
    await conn.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        ' VALUES ($1, \'t358.Doc\', \'custom_field\', \'{"name": "live", "type": "data"}\')',
        conn.tenant_id,
    )
    row = await _doc(conn, docstatus=1, secret="s", custom=json.dumps(values))
    scrubbed = {"secret": "***", "custom": json.dumps({"nickname": "***", "live": "x"})}
    assert await _refusal(_set(conn, row, **scrubbed)) == immutable
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.Doc', true)")
    for wrong in ({"nickname": "***", "gone": "other", "live": "x"}, {"nickname": "***"}):
        assert await _refusal(_set(conn, row, custom=json.dumps(wrong))) == immutable
    row = await _set(conn, row, **scrubbed)
    assert json.loads(row["custom"]) == {"nickname": "***", "live": "x"}

    parent = await _doc(conn)
    line = await insert(conn, LINE, _line(parent, contact="c", custom=json.dumps({"gone": "g"})))
    await _set(conn, parent, docstatus=1)
    await conn.execute("SELECT set_config('app.anonymize_entity', 't358.DocLine', true)")
    after = await update(conn, LINE, line["id"], {"contact": "***", "custom": "{}"})
    assert after is not None
    assert json.loads(after["custom"]) == {}
