"""The audit trail as kernel write hooks (issue #357, ARCHITECTURE.md §19).

These rules used to be the ``audit.log_change`` and
``audit.reject_unsafe_change_log_update`` triggers. Each test here fails
when its hook is removed:

- every write path of the layer (insert, bulk insert, update, upsert,
  delete, raw writes) leaves one ``audit.change_log`` row per changed row,
  with the trigger's ``to_jsonb`` diff, the actor and the request id;
- a bulk write logs with one audit statement, whatever its size;
- the audit log refuses deletes and every update but an anonymization
  scrub of ``diff``.

The scratch table ``t357.audited`` stands in for an entity table; rows use
random tenant ids (no tenant row is needed) and are removed afterwards.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.data import (
    NOW,
    Increment,
    Table,
    TenantConnection,
    delete,
    insert,
    insert_many,
    raw_write,
    update,
    update_where,
    upsert,
)
from erp_core.kernel.audit import (
    KERNEL_AUDITED_TABLES,
    audit_actor,
    audit_request,
    audit_scrub,
    audit_table,
    audited_tables,
    unaudit_table,
)
from erp_core.kernel.audit_catalog import cascades_into_audited
from erp_core.kernel.audit_render import forget_column_types
from erp_core.kernel.catalog_hooks import (
    ensure_catalog_hooks,
    mark_catalog_hooks_stale,
    reload_catalog_hooks,
)
from erp_core.metadata import compiler
from erp_core.metadata.sync import PERMISSION
from erp_core.tables import CHANGE_LOG, ROLE, ROLE_PROFILE, TENANT, USER
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)

pytestmark = pytest.mark.db

_PROBE_ROLE = "Audit Probe 357"

AUDITED = Table(
    "t357.audited",
    columns=(
        *("name", "title", "amount", "payload", "blob", "tags", "due_on", "secret"),
        *("modified_at", "modified_by", "version", "custom"),
    ),
)


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    await connection.execute("CREATE SCHEMA IF NOT EXISTS t357")
    await connection.execute("DROP TABLE IF EXISTS t357.audited")
    await create_entity_table(connection, "t357", "audited")
    await connection.execute(
        "ALTER TABLE t357.audited ADD COLUMN title text, ADD COLUMN amount numeric,"
        " ADD COLUMN payload jsonb, ADD COLUMN blob bytea, ADD COLUMN tags text[],"
        " ADD COLUMN due_on date, ADD COLUMN secret text"
    )
    forget_column_types()
    try:
        yield connection
    finally:
        await connection.execute(
            "DELETE FROM audit.change_log WHERE entity LIKE 't357.%' OR entity = 'test.manual'"
        )
        await connection.execute("DELETE FROM meta.permission WHERE role = $1", _PROBE_ROLE)
        await connection.execute("DROP SCHEMA t357 CASCADE")
        mark_catalog_hooks_stale()  # forget the scratch foreign keys
        await connection.close()


@pytest.fixture(autouse=True)
def _audited_scratch() -> Iterator[None]:
    """Audit the scratch tables (``secret`` redacted) for the test only."""
    audit_table(AUDITED, redact=("secret",))
    try:
        yield
    finally:
        unaudit_table(AUDITED)


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    try:
        yield connection
    finally:
        await connection.close()


class _CountingWrites:
    """Connection proxy that records the write statements sent to Postgres."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection
        self.writes: list[str] = []

    async def fetch(self, query: str, *args: Any) -> Any:
        words = query.split(None, 3)
        verb = words[0].upper()
        if verb in {"INSERT", "DELETE"}:
            self.writes.append(words[2])  # INSERT INTO <t>, DELETE FROM <t>
        elif verb == "UPDATE":
            self.writes.append(words[1])
        return await self._connection.fetch(query, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


async def _log(admin: asyncpg.Connection, tenant: UUID, entity: str = AUDITED.name) -> list[Any]:
    rows = await admin.fetch(
        "SELECT action, document_id, diff, actor, request_id FROM audit.change_log"
        " WHERE tenant_id = $1 AND entity = $2 ORDER BY created_at, id",
        tenant,
        entity,
    )
    return [{**dict(row), "diff": json.loads(row["diff"])} for row in rows]


async def _to_jsonb(admin: asyncpg.Connection, row_id: UUID) -> dict[str, Any]:
    """The row as the old trigger rendered it (``to_jsonb(row)`` minus redactions)."""
    text = await admin.fetchval(
        "SELECT (to_jsonb(t) - 'secret')::text FROM t357.audited t WHERE id = $1", row_id
    )
    return dict(json.loads(text))


async def test_insert_update_delete_leave_one_row_each(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """Typed writes: insert, update and delete rows in the trigger's shape."""
    tenant, actor = uuid.uuid4(), uuid.uuid4()
    async with engine.transaction():
        conn = TenantConnection(engine, tenant)
        with audit_actor(actor), audit_request("req-357"):
            row = await insert(
                conn,
                AUDITED,
                {
                    "name": "A-1",
                    "title": "first",
                    "amount": Decimal("10.50"),
                    "payload": json.dumps({"nested": {"n": 1.5}, "list": [1, "x"]}),
                    "blob": b"\x00\xff",
                    "tags": ["red", "blue"],
                    "due_on": date(2026, 12, 16),
                    "secret": "hidden",
                },
            )
    inserted = await _to_jsonb(admin, row["id"])
    async with engine.transaction():
        conn = TenantConnection(engine, tenant)
        with audit_actor(actor), audit_request("req-357"):
            await update(
                conn,
                AUDITED,
                row["id"],
                {
                    "title": "second",
                    "custom": json.dumps({"tier": "gold"}),
                    "secret": "other",
                    "modified_at": NOW,
                    "version": Increment(1),
                },
            )
            # Bookkeeping only (and a redacted column): nothing to log.
            await update(
                conn, AUDITED, row["id"], {"modified_at": NOW, "secret": "x", "version": 9}
            )
            await delete(conn, AUDITED, row["id"])

    log = await _log(admin, tenant)
    assert [entry["action"] for entry in log] == ["insert", "update", "delete"]
    assert {entry["document_id"] for entry in log} == {row["id"]}
    assert {entry["actor"] for entry in log} == {actor}
    assert {entry["request_id"] for entry in log} == {"req-357"}
    # The insert diff is the stored row exactly as to_jsonb rendered it.
    assert log[0]["diff"] == inserted
    assert "secret" not in log[0]["diff"]
    assert log[0]["diff"]["amount"] == 10.5
    assert log[0]["diff"]["payload"] == {"nested": {"n": 1.5}, "list": [1, "x"]}
    assert log[0]["diff"]["blob"] == "\\x00ff"
    assert log[1]["diff"] == {
        "title": {"old": "first", "new": "second"},
        "custom": {"old": {}, "new": {"tier": "gold"}},
    }
    assert log[2]["diff"]["title"] == "second"
    assert log[2]["diff"]["version"] == 9
    # Exact numeric text, as to_jsonb keeps the scale.
    assert (
        await admin.fetchval(
            "SELECT diff->>'amount' FROM audit.change_log"
            " WHERE tenant_id = $1 AND action = 'insert'",
            tenant,
        )
        == "10.50"
    )


async def test_bulk_insert_writes_one_audit_statement(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """N rows: N audit rows from ONE audit INSERT (set-based, decision 6)."""
    tenant = uuid.uuid4()
    for size in (3, 150):
        counting = _CountingWrites(engine)
        async with engine.transaction():
            conn = TenantConnection(counting, tenant)
            await insert_many(
                conn,
                AUDITED,
                [{"name": f"B-{size}-{index}", "amount": index} for index in range(size)],
            )
            await update_where(conn, AUDITED, {"title": f"bulk {size}"}, {"title": None})
        assert counting.writes == [
            '"t357"."audited"',
            '"audit"."change_log"',
            '"t357"."audited"',
            '"audit"."change_log"',
        ]
    log = await _log(admin, tenant)
    assert [entry["action"] for entry in log].count("insert") == 153
    assert [entry["action"] for entry in log].count("update") == 153


async def test_upsert_logs_insert_then_update(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    tenant = uuid.uuid4()
    async with engine.transaction():
        conn = TenantConnection(engine, tenant)
        first = await upsert(
            conn,
            AUDITED,
            {"name": "U-1", "title": "new"},
            conflict=["name"],
            update={"title": "again"},
        )
        await upsert(
            conn,
            AUDITED,
            {"name": "U-1", "title": "ignored"},
            conflict=["name"],
            update={"title": "again"},
        )
    log = await _log(admin, tenant)
    assert [entry["action"] for entry in log] == ["insert", "update"]
    assert first is not None
    assert {entry["document_id"] for entry in log} == {first["id"]}
    assert log[1]["diff"] == {"title": {"old": "new", "new": "again"}}


async def test_raw_writes_are_audited(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """raw_write fires the hooks: INSERT ... SELECT, UPDATE and DELETE are logged."""
    tenant = uuid.uuid4()
    async with engine.transaction():
        conn = TenantConnection(engine, tenant)
        inserted = await raw_write(
            conn,
            AUDITED,
            "INSERT INTO t357.audited (tenant_id, name, title)"
            " SELECT $1, 'R-' || g, 'raw' FROM generate_series(1, 2) g RETURNING *",
            tenant,
            op="insert",
        )
        await raw_write(
            conn,
            AUDITED,
            "UPDATE t357.audited SET title = 'cooked' WHERE tenant_id = $1 RETURNING *",
            tenant,
            op="update",
            pre_read={"title": "raw"},
        )
        await raw_write(
            conn,
            AUDITED,
            "DELETE FROM t357.audited WHERE tenant_id = $1 RETURNING *",
            tenant,
            op="delete",
            pre_read={"title": "cooked"},
        )
    log = await _log(admin, tenant)
    assert (
        sorted(entry["action"] for entry in log) == ["delete"] * 2 + ["insert"] * 2 + ["update"] * 2
    )
    assert {entry["document_id"] for entry in log} == {row["id"] for row in inserted}
    updates = [entry["diff"] for entry in log if entry["action"] == "update"]
    assert updates == [{"title": {"old": "raw", "new": "cooked"}}] * 2


async def test_rows_without_a_tenant_are_not_audited(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """A global catalogue row (``meta.permission``) has nothing to attribute."""
    assert PERMISSION.name in audited_tables()
    before = await admin.fetchval(
        "SELECT count(*) FROM audit.change_log WHERE entity = $1", PERMISSION.name
    )
    async with engine.transaction():
        await insert(
            engine,
            PERMISSION,
            {"entity_key": "core.Company", "role": _PROBE_ROLE, "permlevel": 0, "module": "core"},
        )
    after = await admin.fetchval(
        "SELECT count(*) FROM audit.change_log WHERE entity = $1", PERMISSION.name
    )
    assert after == before


async def test_no_actor_or_request_outside_their_context(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    tenant = uuid.uuid4()
    async with engine.transaction():
        await insert(TenantConnection(engine, tenant), AUDITED, {"name": "N-1"})
    (entry,) = await _log(admin, tenant)
    assert entry["actor"] is None
    assert entry["request_id"] is None


async def test_a_rolled_back_write_leaves_no_audit_row(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    tenant = uuid.uuid4()
    transaction = engine.transaction()
    await transaction.start()
    await insert(TenantConnection(engine, tenant), AUDITED, {"name": "X-1"})
    inside = await engine.fetchval(
        "SELECT count(*) FROM audit.change_log WHERE tenant_id = $1", tenant
    )
    await transaction.rollback()
    assert inside == 1  # written in the write's transaction
    assert await _log(admin, tenant) == []


# ---------------------------------------------------------------------------
# The audit log is append-only
# ---------------------------------------------------------------------------
async def _manual_row(engine: asyncpg.Connection, tenant: UUID) -> dict[str, Any]:
    with audit_request("req-manual"):
        return await insert(
            TenantConnection(engine, tenant),
            CHANGE_LOG,
            {"entity": "test.manual", "action": "sudo", "diff": json.dumps({"reason": "x"})},
        )


async def test_inserting_into_the_log_stamps_the_request_id(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    tenant = uuid.uuid4()
    row = await _manual_row(engine, tenant)
    assert row["request_id"] == "req-manual"


async def test_log_rows_cannot_be_updated_outside_a_scrub(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    tenant = uuid.uuid4()
    row = await _manual_row(engine, tenant)
    key = (row["id"], row["created_at"])
    conn = TenantConnection(engine, tenant)
    with pytest.raises(errors.ImmutableDocument, match="only be updated by the anonymization"):
        await update(conn, CHANGE_LOG, key, {"diff": json.dumps({"reason": "forged"})})
    with audit_scrub(), pytest.raises(errors.ImmutableDocument, match="may only rewrite the diff"):
        await update(conn, CHANGE_LOG, key, {"action": "insert"})
    with audit_scrub():
        scrubbed = await update(conn, CHANGE_LOG, key, {"diff": json.dumps({"reason": "***"})})
    assert scrubbed is not None
    stored = await admin.fetchrow(
        "SELECT action, diff FROM audit.change_log WHERE id = $1", row["id"]
    )
    assert stored["action"] == "sudo"
    assert json.loads(stored["diff"]) == {"reason": "***"}


async def test_log_rows_cannot_be_deleted_or_rewritten_raw(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    tenant = uuid.uuid4()
    row = await _manual_row(engine, tenant)
    conn = TenantConnection(engine, tenant)
    with audit_scrub(), pytest.raises(errors.ImmutableDocument, match="append-only"):
        await delete(conn, CHANGE_LOG, (row["id"], row["created_at"]))
    with audit_scrub(), pytest.raises(errors.ImmutableDocument, match="may only rewrite the diff"):
        await raw_write(
            conn,
            CHANGE_LOG,
            "UPDATE audit.change_log SET diff = '{}' WHERE tenant_id = $1 RETURNING *",
            tenant,
            op="update",
            pre_read={"id": row["id"]},
        )
    assert await admin.fetchval("SELECT count(*) FROM audit.change_log WHERE id = $1", row["id"])


# ---------------------------------------------------------------------------
# Which tables
# ---------------------------------------------------------------------------
async def test_kernel_and_entity_tables_are_audited(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """The kernel list at import, every meta.entity table once loaded."""
    # The tables that database triggers audited before issue #357.
    kernel = {
        "core.role",
        "core.user_role",
        "core.user_permission",
        "core.role_profile",
        "core.role_profile_role",
        "core.user_role_profile",
        "core.module_profile",
        "core.user_module_profile",
        "core.doc_share",
        "core.tenant_member",
        "core.invitation",
        "core.service_account",
        "core.service_account_secret",
        "core.tenant_asset",
        "meta.customization",
        "meta.permission",
        "meta.record_rule",
        "meta.deleted_custom_field",  # new in issue #482, never had a trigger
        # Entities made in the app, new in issue #564.
        "core.record",
        "core.record_row",
        "meta.custom_entity",
        "meta.custom_entity_version",
        "core.user_view_settings",  # an entity, here because its content is left out (#568)
    }
    assert set(KERNEL_AUDITED_TABLES) == kernel
    assert kernel <= audited_tables()
    assert KERNEL_AUDITED_TABLES["core.tenant_asset"] == frozenset({"data"})
    await ensure_catalog_hooks(TenantConnection(engine, uuid.uuid4()))
    entity_tables = {
        str(row["table_name"]) for row in await admin.fetch("SELECT table_name FROM meta.entity")
    }
    assert entity_tables
    assert entity_tables <= audited_tables()
    assert "audit.change_log" not in audited_tables()
    with pytest.raises(ValueError, match="not audited"):
        audit_table(CHANGE_LOG)


# ---------------------------------------------------------------------------
# Foreign-key cascades into audited tables
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture
async def members(admin: asyncpg.Connection) -> AsyncIterator[dict[str, UUID]]:
    """A tenant, two users and a role granted directly and through a profile."""
    ids = {name: uuid.uuid4() for name in ("tenant", "user", "granter", "role", "profile")}
    tenant = ids["tenant"]
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Audit 357', $2)",
        tenant,
        f"audit357-{tenant.hex[:12]}",
    )
    for name in ("user", "granter"):
        await create_identity_user(admin, ids[name], f"audit357-{ids[name].hex}@test.example")
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', ids[name], tenant
        )
        await admin.execute(
            "INSERT INTO core.tenant_member (tenant_id, user_id) VALUES ($1, $2)"
            " ON CONFLICT DO NOTHING",
            tenant,
            ids[name],
        )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Audit Probe')",
        ids["role"],
        tenant,
    )
    await admin.execute(
        "INSERT INTO core.role_profile (id, tenant_id, name) VALUES ($1, $2, 'Audit Profile')",
        ids["profile"],
        tenant,
    )
    await admin.execute(
        "INSERT INTO core.role_profile_role (tenant_id, profile_id, role_id) VALUES ($1, $2, $3)",
        tenant,
        ids["profile"],
        ids["role"],
    )
    await admin.execute(
        "INSERT INTO core.user_role_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)"
        " ON CONFLICT DO NOTHING",
        tenant,
        ids["user"],
        ids["profile"],
    )
    # The granter's own grant names the user as its granter (SET NULL on delete).
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id, granted_by)"
        " VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
        tenant,
        ids["granter"],
        ids["role"],
        ids["user"],
    )
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant)
    try:
        yield ids
    finally:
        for name in ("user", "granter"):
            await admin.execute('DELETE FROM core."user" WHERE id = $1', ids[name])
            await delete_identity_user(admin, ids[name])
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant)
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant)


async def _actions(admin: asyncpg.Connection, tenant: UUID) -> list[tuple[str, str]]:
    rows = await admin.fetch(
        "SELECT entity, action FROM audit.change_log WHERE tenant_id = $1 ORDER BY entity, action",
        tenant,
    )
    return [(str(row["entity"]), str(row["action"])) for row in rows]


async def test_deleting_a_role_profile_audits_its_cascaded_rows(
    admin: asyncpg.Connection, members: dict[str, UUID]
) -> None:
    """Profile bundle rows and profile assignments go by FK cascade: all audited."""
    tenant = members["tenant"]
    await ensure_catalog_hooks(admin)
    assert {"core.role_profile_role", "core.user_role_profile"} <= {
        key.child for key in cascades_into_audited("core.role_profile")
    }
    async with admin.transaction():
        await delete(TenantConnection(admin, tenant), ROLE_PROFILE, members["profile"])
    actions = await _actions(admin, tenant)
    assert ("core.role_profile", "delete") in actions
    assert ("core.role_profile_role", "delete") in actions
    assert ("core.user_role_profile", "delete") in actions


async def test_deleting_a_user_audits_deleted_and_nulled_rows(
    admin: asyncpg.Connection, members: dict[str, UUID]
) -> None:
    """A global parent: its memberships are deleted, grants it made are nulled."""
    tenant, user = members["tenant"], members["user"]
    await ensure_catalog_hooks(admin)
    async with admin.transaction():
        await delete(admin, USER, user)
    rows = await admin.fetch(
        "SELECT entity, action, diff FROM audit.change_log WHERE tenant_id = $1", tenant
    )
    by_kind = {(str(row["entity"]), str(row["action"])): row for row in rows}
    assert ("core.tenant_member", "delete") in by_kind
    assert ("core.user_role_profile", "delete") in by_kind
    nulled = json.loads(by_kind["core.user_role", "update"]["diff"])
    assert nulled == {"granted_by": {"old": str(user), "new": None}}


async def test_deleting_a_tenant_is_not_audited(
    admin: asyncpg.Connection, members: dict[str, UUID]
) -> None:
    """The whole tenant goes: its cascaded rows leave no audit rows."""
    tenant = members["tenant"]
    await ensure_catalog_hooks(admin)
    assert cascades_into_audited("core.tenant") == []
    await admin.execute(
        'UPDATE core."user" SET active_tenant_id = NULL WHERE active_tenant_id = $1', tenant
    )
    async with admin.transaction():
        await delete(admin, TENANT, tenant)
    assert await _actions(admin, tenant) == []


async def test_a_write_a_kernel_guard_refuses_leaves_no_audit_row(
    admin: asyncpg.Connection, members: dict[str, UUID]
) -> None:
    """Renaming the Administrator role is refused (#360): the savepoint drops its audit row."""
    tenant = members["tenant"]
    role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Administrator')",
        role_id,
        tenant,
    )
    conn = TenantConnection(admin, tenant)
    async with admin.transaction():
        with pytest.raises(errors.ValidationError, match="cannot be removed or renamed"):
            await update(conn, ROLE, role_id, {"name": "Owner"})
        # The transaction goes on; the refused write left nothing behind.
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM audit.change_log WHERE tenant_id = $1 AND document_id = $2",
                tenant,
                role_id,
            )
            == 0
        )


async def test_concurrent_first_loads_install_each_cascade_once(
    admin: asyncpg.Connection, members: dict[str, UUID]
) -> None:
    """Two first loads at once converge: each cascade once, one audit row per cascaded row.

    This proves the result (the catalogue is built locally and swapped in),
    not the lock; the shared loader's lock is covered in test_catalog_hooks.
    """
    mark_catalog_hooks_stale()
    first = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    second = await asyncpg.connect(ENGINE_DSN, statement_cache_size=0)
    try:
        await asyncio.gather(ensure_catalog_hooks(first), ensure_catalog_hooks(second))
    finally:
        await first.close()
        await second.close()
    for parent in ("core.role_profile", "core.user"):
        keys = cascades_into_audited(parent)
        assert keys
        assert len(keys) == len(set(keys))
    tenant = members["tenant"]
    async with admin.transaction():
        await delete(TenantConnection(admin, tenant), ROLE_PROFILE, members["profile"])
    actions = await _actions(admin, tenant)
    assert actions.count(("core.role_profile_role", "delete")) == 1
    assert actions.count(("core.user_role_profile", "delete")) == 1


async def test_a_platform_metadata_change_reloads_the_cascades(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """A foreign key a runtime module install adds is audited after meta_changed."""
    await ensure_catalog_hooks(engine)
    await admin.execute("CREATE TABLE t357.parent (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)")
    await admin.execute(
        "ALTER TABLE t357.audited ADD COLUMN parent_ref uuid"
        " REFERENCES t357.parent (id) ON DELETE CASCADE"
    )
    assert cascades_into_audited("t357.parent") == []  # loaded before the key existed
    # What the meta_changed listener does on a module sync payload.
    compiler._enqueue_invalidation(json.dumps({"module": "t357"}))  # test hook
    await ensure_catalog_hooks(engine)
    assert [key.child for key in cascades_into_audited("t357.parent")] == [AUDITED.name]

    tenant, parent_id = uuid.uuid4(), uuid.uuid4()
    await admin.execute("INSERT INTO t357.parent VALUES ($1, $2)", parent_id, tenant)
    await admin.execute(
        "INSERT INTO t357.audited (tenant_id, name, parent_ref) VALUES ($1, 'P-1', $2)",
        tenant,
        parent_id,
    )
    parent = Table("t357.parent", columns=(), register=False)
    async with engine.transaction():
        await delete(TenantConnection(engine, tenant), parent, parent_id)
    assert [entry["action"] for entry in await _log(admin, tenant)] == ["delete"]


def test_a_registered_tables_redaction_cannot_change() -> None:
    audit_table("t357.redacted", redact=("secret",))
    try:
        audit_table("t357.redacted", redact=("secret",))  # the same: fine
        audit_table("t357.redacted")  # no redaction asked: fine
        with pytest.raises(ValueError, match="redaction cannot change"):
            audit_table("t357.redacted", redact=("other",))
    finally:
        unaudit_table("t357.redacted")


async def test_a_cascade_through_an_unaudited_table_is_audited(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """Top -> mid (not audited) -> audited: deleting top audits the audited rows."""
    await admin.execute("CREATE TABLE t357.top (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)")
    await admin.execute(
        "CREATE TABLE t357.mid (id uuid PRIMARY KEY, tenant_id uuid NOT NULL,"
        " top_ref uuid NOT NULL REFERENCES t357.top (id) ON DELETE CASCADE)"
    )
    await admin.execute(
        "ALTER TABLE t357.audited ADD COLUMN mid_ref uuid"
        " REFERENCES t357.mid (id) ON DELETE CASCADE"
    )
    await reload_catalog_hooks(engine)
    assert "t357.mid" not in audited_tables()
    tenant, top_id, mid_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await admin.execute("INSERT INTO t357.top VALUES ($1, $2)", top_id, tenant)
    await admin.execute("INSERT INTO t357.mid VALUES ($1, $2, $3)", mid_id, tenant, top_id)
    await admin.execute(
        "INSERT INTO t357.audited (tenant_id, name, mid_ref)"
        " VALUES ($1, 'M-1', $2), ($1, 'M-2', $2)",
        tenant,
        mid_id,
    )
    top = Table("t357.top", columns=(), register=False)
    async with engine.transaction():
        await delete(TenantConnection(engine, tenant), top, top_id)
    log = await _log(admin, tenant)
    assert [entry["action"] for entry in log] == ["delete", "delete"]
    assert sorted(entry["diff"]["name"] for entry in log) == ["M-1", "M-2"]


async def test_a_json_true_to_one_change_is_audited(
    admin: asyncpg.Connection, engine: asyncpg.Connection
) -> None:
    """Jsonb tells ``true`` from ``1``: the audit diff does too (``1`` and ``1.0`` are equal)."""
    tenant = uuid.uuid4()
    conn = TenantConnection(engine, tenant)
    async with engine.transaction():
        row = await insert(conn, AUDITED, {"name": "J-1", "payload": json.dumps({"flag": True})})
        await update(conn, AUDITED, row["id"], {"payload": json.dumps({"flag": 1})})
        await update(conn, AUDITED, row["id"], {"payload": json.dumps({"flag": 1.0})})
    log = await _log(admin, tenant)
    assert [entry["action"] for entry in log] == ["insert", "update"]
    assert log[1]["diff"] == {"payload": {"old": {"flag": True}, "new": {"flag": 1}}}
