"""Module upgrade scenarios on the shared local DB (issue #42, §9.6, §22).

File-based scratch modules go through the real upgrade path
(``verify`` + ``apply_module_migrations`` + ``sync_module_metadata`` +
``refresh_orphan_flags`` — the same calls ``erp modules upgrade`` makes)
with checksummed migrations. Two tenants each carry every customization
kind (via ``upgrade_fixtures``); unique module/tenant names per run keep
concurrent agents from colliding, and the fixture deletes everything it
created. Skips without a live database.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool, engine_transaction_for
from erp_core.metadata import compiler
from erp_core.metadata.compiler import MetadataCompileError, get_compiled_entity
from erp_core.metadata.customizations import check_tightening, refresh_orphan_flags
from erp_core.metadata.patches import PatchError
from erp_core.metadata.sync import sync_module_metadata
from erp_core.modules.migrations import (
    MigrationChecksumError,
    apply_module_migrations,
    verify_module_migrations,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools" / "ci"))

import upgrade_fixtures as uf
import upgrade_snapshot as snap

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db


async def _connect() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(ADMIN_DSN)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


def _link_dir(link: Path, target: Path) -> None:
    """Symlink ``target`` at ``link``, or copy it where symlinks need privileges (Windows)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        shutil.copytree(target, link)


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await _connect()
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def _pool_teardown() -> AsyncIterator[None]:
    try:
        yield
    finally:
        compiler.invalidate_all_cached()
        await close_pool()


def _entity_yaml(module: str, fields: list[dict[str, Any]]) -> str:
    lines = [
        "entity: Widget",
        f"module: {module}",
        f"table: {module}.widget",
        "label: Widget",
        "fields:",
    ]
    for field in fields:
        lines.append(f"  - name: {field['name']}")
        lines.append(f"    type: {field['type']}")
        lines.append(f"    label: {field.get('label', field['name'])}")
        if field.get("required"):
            lines.append("    required: true")
        if field.get("options"):
            lines.append(f"    options: {json.dumps(field['options'])}")
        if field.get("default"):
            lines.append(f"    default: {json.dumps(field['default'])}")
        if field.get("in_list_view"):
            lines.append("    in_list_view: true")
    return "\n".join(lines) + "\n"


_SQL_TYPES = {"data": "text", "select": "text", "int": "integer"}


def _create_table_sql(module: str) -> str:
    columns = ",\n".join(f"  {f['name']} {_SQL_TYPES[f['type']]}" for f in V1_FIELDS)
    return (
        f"create schema if not exists {module};\n"
        f"create table {module}.widget (\n"
        "  id uuid primary key default gen_random_uuid(),\n"
        "  tenant_id uuid not null,\n"
        f"{columns}\n"
        ");\n"
    )


def _add_columns_sql(module: str, fields: list[dict[str, Any]]) -> str:
    known = {f["name"] for f in V1_FIELDS}
    return (
        "".join(
            f"alter table {module}.widget add column if not exists {f['name']} "
            f"{_SQL_TYPES[f['type']]};\n"
            for f in fields
            if f["name"] not in known
        )
        or "select 1;\n"
    )


def _write_module(
    root: Path,
    module: str,
    *,
    fields: list[dict[str, Any]],
    with_kanban: bool = True,
    extra_migration: bool = False,
) -> Path:
    """Write a file-based scratch module; return its ``migrations/`` dir."""
    base = root / "modules" / module
    (base / "metadata" / "entities").mkdir(parents=True, exist_ok=True)
    (base / "metadata" / "views").mkdir(parents=True, exist_ok=True)
    migrations = base / "migrations"
    migrations.mkdir(parents=True, exist_ok=True)
    (base / "module.yaml").write_text(f"name: {module}\ntitle: Upgrade scratch\nversion: 1.0.0\n")
    (base / "metadata" / "entities" / "Widget.yaml").write_text(_entity_yaml(module, fields))
    form_children = "\n".join(
        f"          - field: {{ id: f_{f['name']}, field: {f['name']} }}"
        for f in fields
        if f["name"] != "code" or True
    )
    stale_kanban = base / "metadata" / "views" / "Widget.kanban.yaml"
    if not with_kanban and stale_kanban.exists():
        # A real upgrade deletes the view file; the sync deactivates the
        # view and orphan detection flags its patches.
        stale_kanban.unlink()
    (base / "metadata" / "views" / "Widget.form.yaml").write_text(
        "view: Widget.form\n"
        f"entity: {module}.Widget\n"
        "type: form\n"
        "layout:\n"
        "  - section: { id: sec_main }\n"
        "    children:\n"
        f"{form_children}\n"
    )
    list_columns = "\n".join(
        f"      - column: {{ id: c_{f['name']}, field: {f['name']} }}" for f in fields
    )
    (base / "metadata" / "views" / "Widget.list.yaml").write_text(
        "view: Widget.list\n"
        f"entity: {module}.Widget\n"
        "type: list\n"
        "layout:\n"
        "  - table: { id: tbl_main }\n"
        "    children:\n"
        f"{list_columns}\n"
    )
    if with_kanban:
        (base / "metadata" / "views" / "Widget.kanban.yaml").write_text(
            "view: Widget.kanban\n"
            f"entity: {module}.Widget\n"
            "type: kanban\n"
            "layout:\n"
            "  - board: { id: kb_main }\n"
            "    children:\n"
            "      - card: { id: k_title, field: title }\n"
        )
    (base / "metadata" / "permissions.yaml").write_text(
        "permissions:\n"
        f"  - entity: {module}.Widget\n"
        "    role: Tenant Admin\n"
        "    permlevel: 0\n"
        "    read: true\n"
        "    write: true\n"
        "    create: true\n"
        "    delete: true\n"
        "    submit: true\n"
        "    cancel: true\n"
        "    export: true\n"
        "    print: true\n"
    )
    # A real table: the sync creates the access-path indexes of list, filter and
    # search fields, which needs the columns to exist. 0001 never changes between
    # writes (its checksum is verified); later fields arrive through 0002.
    (migrations / "0001_init.sql").write_text(_create_table_sql(module))
    if extra_migration:
        (migrations / "0002_add.sql").write_text(_add_columns_sql(module, fields))
    return migrations


V1_FIELDS: list[dict[str, Any]] = [
    {"name": "title", "type": "data", "label": "Title"},
    {"name": "code", "type": "data", "label": "Code"},
    {"name": "priority", "type": "int", "label": "Priority"},
]


async def _make_member(admin: asyncpg.Connection, tag: str) -> tuple[UUID, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"up42-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Up42 {tag}",
        f"up42-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return tenant_id, user_id


async def _compile(admin: asyncpg.Connection, tenant_id: UUID, user_id: UUID, entity: str) -> Any:
    async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as tx:
        document, _etag = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity)
        return document


@pytest_asyncio.fixture
async def scratch_upgrade(
    admin: asyncpg.Connection, tmp_path: Path
) -> AsyncIterator[dict[str, Any]]:
    """Install v1 + every customization kind on two tenants (real sync path)."""
    module = f"up42{uuid.uuid4().hex[:10]}"
    _link_dir(tmp_path / "schemas", REPO_ROOT / "schemas")
    migrations = _write_module(tmp_path, module, fields=V1_FIELDS)
    await apply_module_migrations(admin, module, migrations)
    result = await sync_module_metadata(module, conn=admin, repo_root=tmp_path)
    assert result.changed

    entity_key = f"{module}.Widget"
    members = [await _make_member(admin, f"{module[:8]}-{i}") for i in (0, 1)]
    for tenant_id, _user_id in members:
        for kind, target, payload in uf.upgrade_customizations_for(
            entity_key,
            form_key=f"{entity_key}.form",
            list_key=f"{entity_key}.list",
            kanban_key=f"{entity_key}.kanban",
            form_move_target="f_priority",
            list_move_target="c_priority",
        ):
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, $3, $4::jsonb)",
                tenant_id,
                target,
                kind,
                json.dumps(payload),
            )
    state: dict[str, Any] = {
        "module": module,
        "entity_key": entity_key,
        "members": members,
        "root": tmp_path,
        "migrations": migrations,
    }
    try:
        yield state
    finally:
        for tenant_id, user_id in members:
            await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        await admin.execute("DELETE FROM meta.module_migrations WHERE module = $1", module)
        # Left behind, a row makes every later `erp tenant create` fail with "unknown module".
        await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", module)
        await admin.execute("DELETE FROM core.managed_index WHERE schema_name = $1", module)
        await admin.execute(f"DROP SCHEMA IF EXISTS {module} CASCADE")
        await admin.execute("DELETE FROM meta.permission WHERE module = $1", module)
        await admin.execute("DELETE FROM meta.view WHERE module = $1", module)
        await admin.execute("DELETE FROM meta.field WHERE module = $1", module)
        await admin.execute("DELETE FROM meta.entity WHERE module = $1", module)
        compiler.invalidate_all_cached()


async def _upgrade_to(
    admin: asyncpg.Connection,
    state: dict[str, Any],
    fields: list[dict[str, Any]],
    *,
    with_kanban: bool = True,
    extra_migration: bool = True,
) -> dict[str, Any]:
    """Rewrite the module YAML and run the real upgrade path (verify first)."""
    module = state["module"]
    root: Path = state["root"]
    migrations: Path = state["migrations"]
    _write_module(
        root, module, fields=fields, with_kanban=with_kanban, extra_migration=extra_migration
    )
    await verify_module_migrations(admin, [(module, migrations)])
    await apply_module_migrations(admin, module, migrations)
    await sync_module_metadata(module, conn=admin, repo_root=root)
    return await refresh_orphan_flags(admin)


def _snapshot_key(tenant_id: UUID, entity_key: str) -> str:
    return f"{tenant_id}:{entity_key}"


async def _snapshot_all(admin: asyncpg.Connection, state: dict[str, Any]) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    for tenant_id, user_id in state["members"]:
        document = await _compile(admin, tenant_id, user_id, state["entity_key"])
        raw = document.model_dump() if hasattr(document, "model_dump") else dict(document)
        snapshot[_snapshot_key(tenant_id, state["entity_key"])] = snap.snapshot_to_canonical(raw)
    return snapshot


async def test_additive_upgrade_keeps_every_customization(
    admin: asyncpg.Connection, scratch_upgrade: dict[str, Any], _pool_teardown: None
) -> None:
    """(a) New field + layout item + migration: nothing orphans, diff is exact."""
    before = await _snapshot_all(admin, scratch_upgrade)
    assert len(before) == 2  # two tenants compiled

    v2_fields: list[dict[str, Any]] = [
        *V1_FIELDS,
        {
            "name": "status",
            "type": "select",
            "label": "Status",
            "options": {"choices": ["Open", "Done"]},
            "default": "Open",
            "in_list_view": True,
        },
    ]
    await _upgrade_to(admin, scratch_upgrade, v2_fields)

    report = await refresh_orphan_flags(admin)
    assert report["orphaned"] == []

    after = await _snapshot_all(admin, scratch_upgrade)
    diffs = snap.diff_snapshots(before, after)
    expected = [
        _snapshot_key(t, scratch_upgrade["entity_key"]) for t, _ in scratch_upgrade["members"]
    ]
    ok, problems = snap.expected_diff_allows(diffs, expected)
    assert ok, (
        "upgrade diff differs from the reviewable list:\n"
        + "\n".join(problems)
        + "\n"
        + "\n".join(f"--- {key}\n" + "\n".join(lines) for key, lines in diffs.items())
    )
    for key in expected:
        assert '"status"' in "\n".join(diffs[key])
    # Every customization still applies: custom field present, tighten kept,
    # rename kept (#41: the label override and the set_props rename agree).
    for tenant_id, user_id in scratch_upgrade["members"]:
        document = await _compile(admin, tenant_id, user_id, scratch_upgrade["entity_key"])
        names = {field.name for field in document.fields}
        assert {"title", "code", "priority", "status", "x_topic"} <= names
        title = next(f for f in document.fields if f.name == "title")
        assert title.required is True
        assert title.label == "Tenant label"


async def test_removal_orphans_and_tenant_keeps_working(
    admin: asyncpg.Connection, scratch_upgrade: dict[str, Any], _pool_teardown: None
) -> None:
    """(b) Dropping a field + the kanban view orphans exactly those rows.

    The dropped field (`title`) orphans both property overrides (the
    required tighten and the #41 label rename); the dropped view orphans
    the kanban patch. The form/list patches only touch `code` elements
    that survive, so they keep applying and the tenant keeps working on a
    valid compiled entity.
    """
    v2_fields: list[dict[str, Any]] = [f for f in V1_FIELDS if f["name"] != "title"]
    report = await _upgrade_to(
        admin, scratch_upgrade, v2_fields, with_kanban=False, extra_migration=True
    )
    orphaned = {(row["target"], row["kind"]) for row in report["orphaned"]}
    entity_key = scratch_upgrade["entity_key"]
    assert (entity_key, "property_override") in orphaned
    assert (f"{entity_key}.kanban", "view_patch") in orphaned
    override_rows = [row for row in report["orphaned"] if row["kind"] == "property_override"]
    assert len(override_rows) == 2 * len(scratch_upgrade["members"])
    assert len(report["orphaned"]) == 3 * len(scratch_upgrade["members"])
    assert all("title" in row["reason"] for row in override_rows)
    for tenant_id, user_id in scratch_upgrade["members"]:
        document = await _compile(admin, tenant_id, user_id, entity_key)
        assert {f.name for f in document.fields} == {"code", "priority", "x_topic"}
        assert set(document.views) == {"form", "list"}


async def test_name_collision_fails_loud_naming_the_field(
    admin: asyncpg.Connection, scratch_upgrade: dict[str, Any], _pool_teardown: None
) -> None:
    """(c) A base field landing on a tenant custom field name: fail loud.

    The compiler rejects the collision naming the field (no silent
    overwrite); the runbook tells admins to rename via expand/contract.
    """
    collision = [
        *V1_FIELDS,
        {"name": "x_topic", "type": "data", "label": "Topic (module)"},
    ]
    module = scratch_upgrade["module"]
    root: Path = scratch_upgrade["root"]
    migrations: Path = scratch_upgrade["migrations"]
    _write_module(root, module, fields=collision, extra_migration=True)
    await verify_module_migrations(admin, [(module, migrations)])
    await apply_module_migrations(admin, module, migrations)
    await sync_module_metadata(module, conn=admin, repo_root=root)
    tenant_id, user_id = scratch_upgrade["members"][0]
    with pytest.raises(MetadataCompileError, match=r"x_topic.*already exists"):
        await _compile(admin, tenant_id, user_id, scratch_upgrade["entity_key"])


async def test_tighten_only_decides_after_upgrade(
    admin: asyncpg.Connection, scratch_upgrade: dict[str, Any], _pool_teardown: None
) -> None:
    """(d) A base that tightens onto the tenant's tighten still compiles."""
    v2_fields: list[dict[str, Any]] = [
        {"name": "title", "type": "data", "label": "Title", "required": True},
        {"name": "code", "type": "data", "label": "Code"},
        {"name": "priority", "type": "int", "label": "Priority"},
    ]
    await _upgrade_to(admin, scratch_upgrade, v2_fields)
    for tenant_id, user_id in scratch_upgrade["members"]:
        document = await _compile(admin, tenant_id, user_id, scratch_upgrade["entity_key"])
        assert next(f for f in document.fields if f.name == "title").required is True
    # And a loosening is still refused with the property named.
    with pytest.raises(PatchError, match="required"):
        check_tightening("required", True, False, source="upgrade:test")
    with pytest.raises(PatchError, match="max_length"):
        check_tightening("max_length", 30, 50, source="upgrade:test")


async def test_rerun_is_noop_and_tamper_is_refused(
    admin: asyncpg.Connection, scratch_upgrade: dict[str, Any], _pool_teardown: None
) -> None:
    """(e) Re-running the upgrade applies nothing; tampering fails checksums."""
    module = scratch_upgrade["module"]
    migrations: Path = scratch_upgrade["migrations"]
    root: Path = scratch_upgrade["root"]
    await _upgrade_to(admin, scratch_upgrade, V1_FIELDS)
    rerun = await apply_module_migrations(admin, module, migrations)
    assert rerun.applied == ()
    resync = await sync_module_metadata(module, conn=admin, repo_root=root)
    assert resync.changed is False
    first = migrations / "0001_init.sql"
    first.write_text("select 2;\n")
    with pytest.raises(MigrationChecksumError):
        await verify_module_migrations(admin, [(module, migrations)])
