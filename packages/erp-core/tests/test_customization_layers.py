"""Customization layers: kinds, tighten-only rules, orphans (issue #16, §8).

Pure unit tests cover the kind registry (unknown kinds and malformed
payloads fail with a clear error) and the tighten-only table (every
property is tested in both directions, through the compile path in
``patches.apply_entity_patch`` AND the write-time path in
``customizations.check_tightening`` — the same rule, one function).

The database tests run the acceptance criterion end to end on the shared
local database with a self-cleaning scratch module: install v1, add one
customization of every kind, upgrade to a v2 that removes a field and a
view, and prove unaffected customizations still apply, orphans are
flagged and skipped (never crashed, never applied), loosenings are
rejected, and restoring the target in v3 revives the orphans.

The ``scratch_module`` fixture builds the representative customizations
so ticket #42 can reuse it as a CI job builder.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.db import close_pool, engine_transaction_for
from erp_core.metadata import compiler
from erp_core.metadata.compiler import (
    MetadataCompileError,
    compile_entity_document,
    get_compiled_entity,
)
from erp_core.metadata.customizations import (
    CUSTOMIZATION_KINDS,
    check_permission_ceiling,
    check_tightening,
    find_orphan_reason,
    refresh_orphan_flags,
    validate_customization_payload,
)
from erp_core.metadata.patches import PatchError, apply_entity_patch
from erp_core.testing import create_identity_user, delete_identity_user

# ---------------------------------------------------------------------------
# Pure unit tests: kind registry.
# ---------------------------------------------------------------------------


def _source(kind: str) -> str:
    return f"test ({kind})"


def _valid_payload(kind: str) -> Any:
    if kind == "custom_field":
        return {"name": "x_note", "type": "data", "label": "Note"}
    if kind == "property_override":
        return {"field": "title", "property": "required", "value": True}
    if kind == "view_patch":
        return {"operations": [{"op": "hide", "ref": "f_title"}]}
    if kind == "naming_override":
        return {"series": "SCR-.#####"}
    if kind == "permission_rule":
        return {
            "entity": "scratch.Widget",
            "role": "Tenant Admin",
            "permlevel": 0,
            "read": True,
            "write": False,
            "create": False,
            "delete": False,
            "submit": False,
            "cancel": False,
            "amend": False,
            "email": False,
            "report": False,
            "import": False,
            "export": False,
            "print": False,
            "share": False,
            "set_user_permissions": False,
        }
    if kind == "record_rule":
        return {
            "entity": "scratch.Widget",
            "roles": ["Sales User"],
            "apply_to": ["read"],
            "filter": {"field": "owner_id", "op": "=", "value": "$user.id"},
        }
    if kind == "theme":
        return {
            "id": "test",
            "name": "Test",
            "extends": "justerp",
            "colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}},
            "radius": {"radius-md": "8px"},
        }
    if kind == "string_override":
        return {"language": "de", "value": "Mandantenname"}
    if kind == "workflow":
        return {
            "workflow": "approval",
            "states": [
                {"name": "Draft", "docstatus": 0},
                {"name": "Approved", "docstatus": 1},
            ],
            "transitions": [
                {
                    "name": "Approve",
                    "from": "Draft",
                    "to": "Approved",
                    "roles": ["Tenant Admin"],
                }
            ],
        }
    return {"anything": "accepted"}


@pytest.mark.parametrize("kind", CUSTOMIZATION_KINDS)
def test_registry_accepts_every_known_kind(kind: str) -> None:
    assert validate_customization_payload(kind, _valid_payload(kind), source=_source(kind))


def test_registry_rejects_unknown_kind() -> None:
    with pytest.raises(errors.ValidationError, match="unknown customization kind 'spell'"):
        validate_customization_payload("spell", {"name": "x"}, source=_source("spell"))


@pytest.mark.parametrize(
    ("kind", "payload", "match"),
    [
        ("custom_field", {"type": "data"}, "valid field name"),
        ("custom_field", {"name": "x", "type": "nope"}, "unknown type"),
        ("property_override", {"property": "required"}, "needs a 'value'"),
        ("property_override", {"property": "color", "value": True}, "needs 'property'"),
        ("property_override", {"property": "label", "value": ""}, "non-empty string"),
        (
            "property_override",
            {"field": "title", "property": "required", "value": "yes"},
            "must be true or false",
        ),
        (
            "property_override",
            {"field": "title", "property": "permlevel", "value": -1},
            "integer >= 0",
        ),
        (
            "custom_field",
            {"name": "x", "type": "data", "personal_data": "yes"},
            "must be true or false",
        ),
        ("view_patch", {"operations": []}, "non-empty 'operations' list"),
        (
            "view_patch",
            {"operations": [{"op": "vanish", "ref": "f_x"}]},
            "unknown op 'vanish'",
        ),
        ("naming_override", {"series": ""}, "series"),
        ("permission_rule", {"entity": "scratch.Widget"}, "non-empty 'role'"),
        (
            "record_rule",
            {
                "entity": "scratch.Widget",
                "roles": "admin",
                "filter": {"field": "title", "op": "=", "value": "x"},
            },
            "must be a list of strings",
        ),
        ("workflow", {}, "non-empty mapping"),
    ],
)
def test_registry_rejects_malformed_payloads(kind: str, payload: Any, match: str) -> None:
    with pytest.raises(errors.ValidationError, match=match):
        validate_customization_payload(kind, payload, source=_source(kind))


def test_custom_field_accepts_personal_data_flag() -> None:
    """Write-time validation carries the GDPR flag to the compiler (#71)."""
    assert validate_customization_payload(
        "custom_field",
        {"name": "nick", "type": "data", "personal_data": True},
        source="scratch custom_field",
    ) == {"name": "nick", "type": "data", "personal_data": True}


# ---------------------------------------------------------------------------
# Pure unit tests: tighten-only table, both paths, both directions.
# ---------------------------------------------------------------------------


def _base_doc() -> dict[str, Any]:
    return {
        "key": "scratch.Widget",
        "fields": [
            {
                "name": "title",
                "type": "data",
                "label": "Title",
                "required": False,
                "read_only": False,
                "unique": False,
                "permlevel": 0,
                "storage": "column",
                "options": {"choices": ["a", "b"], "max_length": 40},
            },
            {
                "name": "code",
                "type": "data",
                "label": "Code",
                "required": True,
                "read_only": True,
                "unique": True,
                "permlevel": 2,
                "storage": "column",
                "options": {"max_length": 10},
            },
        ],
    }


def _field(doc: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in doc["fields"] if item["name"] == name)


def _is_hidden(layout: list[dict[str, Any]], element_id: str) -> bool:
    """True when the layout element with ``element_id`` carries hidden: true."""
    for node in layout:
        if not isinstance(node, dict):
            continue
        for value in node.values():
            if (
                isinstance(value, dict)
                and value.get("id") == element_id
                and value.get("hidden") is True
            ):
                return True
            if isinstance(value, dict):
                nested = value.get("children")
                if isinstance(nested, list) and _is_hidden(nested, element_id):
                    return True
        children = node.get("children")
        if isinstance(children, list) and _is_hidden(children, element_id):
            return True
    return False


@pytest.mark.parametrize(
    ("prop", "tight", "loose", "pattern"),
    [
        ("required", True, False, "required"),
        ("read_only", True, False, "read-only"),
        ("unique", True, False, "unique"),
        ("permlevel", 3, 1, "permlevel"),
    ],
)
def test_tighten_only_flags_and_levels(prop: str, tight: Any, loose: Any, pattern: str) -> None:
    base_name = "title"
    # Write-time path first: the shared function writers call.
    check_tightening(prop, False if prop != "permlevel" else 0, tight, source="write:test")
    with pytest.raises(PatchError, match=pattern):
        check_tightening(prop, True if prop != "permlevel" else 2, loose, source="write:test")
    # Compile path through the patch engine enforces the same rule.
    if prop == "permlevel":
        compiled = apply_entity_patch(
            _base_doc(),
            {"modify_fields": [{"name": base_name, "permlevel": tight}]},
            source="tenant:test",
        )
        assert _field(compiled, base_name)["permlevel"] == tight
        with pytest.raises(PatchError, match="permlevel"):
            apply_entity_patch(
                {"key": "scratch.Widget", "fields": [{**_field(_base_doc(), "code")}]},
                {"modify_fields": [{"name": "code", "permlevel": loose}]},
                source="tenant:test",
            )
    else:
        compiled = apply_entity_patch(
            _base_doc(),
            {"modify_fields": [{"name": base_name, prop: tight}]},
            source="tenant:test",
        )
        assert _field(compiled, base_name)[prop] is True
        with pytest.raises(PatchError, match=pattern):
            apply_entity_patch(
                _base_doc(),
                {"modify_fields": [{"name": "code", prop: loose}]},
                source="tenant:test",
            )


def test_tighten_only_choices_narrow_but_never_widen() -> None:
    check_tightening("choices", ["a", "b"], ["a"], source="write:test")
    with pytest.raises(PatchError, match="widen"):
        check_tightening("choices", ["a", "b"], ["a", "z"], source="write:test")
    compiled = apply_entity_patch(
        _base_doc(),
        {"modify_fields": [{"name": "title", "options": {"choices": ["a"]}}]},
        source="tenant:test",
    )
    assert _field(compiled, "title")["options"]["choices"] == ["a"]
    with pytest.raises(PatchError, match="widen"):
        apply_entity_patch(
            _base_doc(),
            {"modify_fields": [{"name": "title", "options": {"choices": ["a", "z"]}}]},
            source="tenant:test",
        )


def test_tighten_only_max_length_falls_but_never_rises() -> None:
    check_tightening("max_length", 40, 10, source="write:test")
    with pytest.raises(PatchError, match="max_length"):
        check_tightening("max_length", 10, 40, source="write:test")
    compiled = apply_entity_patch(
        _base_doc(),
        {"modify_fields": [{"name": "title", "options": {"max_length": 10}}]},
        source="tenant:test",
    )
    assert _field(compiled, "title")["options"]["max_length"] == 10
    with pytest.raises(PatchError, match="max_length"):
        apply_entity_patch(
            _base_doc(),
            {"modify_fields": [{"name": "code", "options": {"max_length": 99}}]},
            source="tenant:test",
        )


@pytest.mark.parametrize(
    ("prop", "new"), [("type", "int"), ("target", "x.Y"), ("storage", "custom")]
)
def test_tighten_only_structural_properties_are_immutable(prop: str, new: Any) -> None:
    with pytest.raises(PatchError, match="structural"):
        check_tightening(prop, "column" if prop == "storage" else "data", new, source="w")
    with pytest.raises(PatchError, match="structural"):
        apply_entity_patch(
            _base_doc(),
            {"modify_fields": [{"name": "title", prop: new}]},
            source="tenant:test",
        )
    # Restating the current value is a no-op, not an error.
    check_tightening(
        prop,
        "column" if prop == "storage" else "data",
        "column" if prop == "storage" else "data",
        source="w",
    )


@pytest.mark.parametrize(("prop", "value"), [("label", "Renamed"), ("in_list_view", False)])
def test_tighten_only_free_properties_accept_anything(prop: str, value: Any) -> None:
    check_tightening(prop, "Title", value, source="write:test")
    compiled = apply_entity_patch(
        _base_doc(),
        {"modify_fields": [{"name": "title", prop: value}]},
        source="tenant:test",
    )
    assert _field(compiled, "title")[prop] == value


def test_permission_ceiling_rejects_grants_above_the_module() -> None:
    with pytest.raises(errors.ValidationError, match="write"):
        check_permission_ceiling(
            frozenset({"read"}),
            frozenset({"read", "write"}),
            entity_key="scratch.Widget",
            role="Sales User",
            source="test",
        )
    # A subset of the grant is a tightening: accepted.
    check_permission_ceiling(
        frozenset({"read", "write"}),
        frozenset({"read"}),
        entity_key="scratch.Widget",
        role="Sales User",
        source="test",
    )


# ---------------------------------------------------------------------------
# Pure unit tests: orphan classification.
# ---------------------------------------------------------------------------


def test_find_orphan_reason() -> None:
    fields = {"title", "code"}
    views = {"scratch.Widget.form"}
    assert (
        find_orphan_reason(
            kind="property_override",
            target="scratch.Widget",
            payload={"field": "title", "property": "label", "value": "T"},
            entity_active=True,
            active_fields=fields,
            active_views=views,
        )
        is None
    )
    assert "gone" in (
        find_orphan_reason(
            kind="property_override",
            target="scratch.Widget",
            payload={"field": "gone", "property": "label", "value": "T"},
            entity_active=True,
            active_fields=fields,
            active_views=views,
        )
        or ""
    )
    assert "no longer exists" in (
        find_orphan_reason(
            kind="view_patch",
            target="scratch.Widget.list",
            payload={"operations": [{"op": "hide", "ref": "c_x"}]},
            entity_active=True,
            active_fields=fields,
            active_views=views,
        )
        or ""
    )
    assert "no longer exists" in (
        find_orphan_reason(
            kind="custom_field",
            target="scratch.Gone",
            payload={"name": "x", "type": "data"},
            entity_active=False,
            active_fields=fields,
            active_views=views,
        )
        or ""
    )
    # A view_patch whose row target lives but whose payload target is gone
    # still applies to the row target: not an orphan.
    assert (
        find_orphan_reason(
            kind="view_patch",
            target="scratch.Widget.form",
            payload={"target": "scratch.Widget.gone", "operations": [{"op": "hide", "ref": "x"}]},
            entity_active=True,
            active_fields=fields,
            active_views=views,
        )
        is None
    )


# ---------------------------------------------------------------------------
# Database tests: the upgrade acceptance criterion end to end.
# ---------------------------------------------------------------------------

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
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


async def _make_member(admin: asyncpg.Connection, tag: str) -> tuple[UUID, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"layers16-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Layers16 {tag}",
        f"layers16-{tag}-{tenant_id.hex[:12]}",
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


def _permission_payload(entity_key: str, *, write: bool) -> dict[str, Any]:
    return {
        "entity": entity_key,
        "role": "Tenant Admin",
        "permlevel": 0,
        "read": True,
        "write": write,
        "create": False,
        "delete": False,
        "submit": False,
        "cancel": False,
        "amend": False,
        "email": False,
        "report": False,
        "import": False,
        "export": False,
        "print": False,
        "share": False,
        "set_user_permissions": False,
    }


@pytest_asyncio.fixture
async def scratch_module(
    admin: asyncpg.Connection,
) -> AsyncIterator[dict[str, Any]]:
    """Install scratch module v1 plus one customization of every kind.

    Reusable builder for the upgrade scenario (ticket #42 reuses it as a
    CI job): returns the entity key, tenant, view keys, and a ``v2`` /
    ``v3`` upgrade helper pair that remove / restore a field and a view.
    """
    tenant_id, user_id = await _make_member(admin, "up")
    suffix = uuid.uuid4().hex[:10]
    module = f"scratch16{suffix}"
    entity_key = f"{module}.Widget"
    form_key = f"{entity_key}.form"
    list_key = f"{entity_key}.list"
    kanban_key = f"{entity_key}.kanban"
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, definition)"
        " VALUES ($1, $2, $3, $4, $5::jsonb)",
        entity_key,
        module,
        "scratch16.widget",
        "Widget",
        json.dumps(
            {
                "entity": "Widget",
                "fields": [
                    {"name": "title", "type": "data"},
                    {"name": "code", "type": "data"},
                    {"name": "priority", "type": "int"},
                ],
            }
        ),
    )
    for fieldname, fieldtype, label in (
        ("title", "data", "Title"),
        ("code", "data", "Code"),
        ("priority", "int", "Priority"),
    ):
        await admin.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label)"
            " VALUES ($1, $2, $3, $4, $5)",
            entity_key,
            fieldname,
            module,
            fieldtype,
            label,
        )
    for view_key, view_type, layout in (
        (
            form_key,
            "form",
            [
                {
                    "section": {"id": "sec_main"},
                    "children": [
                        {"field": {"id": "f_title", "field": "title"}},
                        {"field": {"id": "f_priority", "field": "priority"}},
                    ],
                }
            ],
        ),
        (
            list_key,
            "list",
            [
                {
                    "table": {"id": "tbl_main"},
                    "children": [
                        {"column": {"id": "c_title", "field": "title"}},
                    ],
                }
            ],
        ),
        (
            kanban_key,
            "kanban",
            [
                {
                    "board": {"id": "kb_main"},
                    "children": [
                        {"card": {"id": "k_title", "field": "title"}},
                    ],
                }
            ],
        ),
    ):
        await admin.execute(
            "INSERT INTO meta.view (key, entity_key, view_type, module, layout)"
            " VALUES ($1, $2, $3, $4, $5::jsonb)",
            view_key,
            entity_key,
            view_type,
            module,
            json.dumps(layout),
        )
    # Module grants: Tenant Admin may read (the ceiling customizations
    # tighten against).
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module, can_read,"
        "  can_write, can_create, can_delete, can_submit, can_cancel,"
        "  can_export, can_print, if_owner)"
        " VALUES ($1, 'Tenant Admin', 0, $2, true,"
        "  false, false, false, false, false, false, false, false)",
        entity_key,
        module,
    )
    # One customization of every kind for the tenant (v1 targets all live).
    customizations = [
        ("custom_field", {"name": "x_note", "type": "data", "label": "Note"}),
        ("property_override", {"field": "title", "property": "required", "value": True}),
        ("property_override", {"field": "priority", "property": "label", "value": "Prio"}),
        # The kanban view is dropped in v2, so this patch becomes the orphan
        # (form/list views are synthesized when missing, kanban is not).
        (
            "view_patch",
            {"target": kanban_key, "operations": [{"op": "hide", "ref": "k_title"}]},
        ),
        ("naming_override", {"series": "SCR-.#####"}),
        ("permission_rule", _permission_payload(entity_key, write=False)),
        (
            "record_rule",
            {
                "entity": entity_key,
                "roles": ["Tenant Admin"],
                "apply_to": ["read"],
                "filter": {"field": "title", "op": "=", "value": "x"},
            },
        ),
    ]
    for kind, payload in customizations:
        validated = validate_customization_payload(kind, payload, source=f"scratch {kind}")
        stored = dict(validated) if isinstance(validated, dict) else validated
        row_target = kanban_key if kind == "view_patch" else entity_key
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, $3, $4::jsonb)",
            tenant_id,
            row_target,
            kind,
            json.dumps(stored),
        )

    async def upgrade_to_v2() -> None:
        """Simulate the module upgrade: drop a field and the kanban view."""
        await admin.execute(
            "UPDATE meta.field SET is_active = false WHERE entity_key = $1 AND fieldname = $2",
            entity_key,
            "priority",
        )
        await admin.execute("UPDATE meta.view SET is_active = false WHERE key = $1", kanban_key)

    async def upgrade_to_v3() -> None:
        """Restore the v2 removals: orphans must revive."""
        await admin.execute(
            "UPDATE meta.field SET is_active = true WHERE entity_key = $1 AND fieldname = $2",
            entity_key,
            "priority",
        )
        await admin.execute("UPDATE meta.view SET is_active = true WHERE key = $1", kanban_key)

    state: dict[str, Any] = {
        "tenant_id": tenant_id,
        "user_id": user_id,
        "module": module,
        "entity_key": entity_key,
        "form_key": form_key,
        "list_key": list_key,
        "kanban_key": kanban_key,
        "upgrade_to_v2": upgrade_to_v2,
        "upgrade_to_v3": upgrade_to_v3,
    }
    try:
        yield state
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE target LIKE $1", f"{entity_key}%")
        await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", entity_key)
        await admin.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", entity_key)
        await admin.execute("DELETE FROM meta.view WHERE entity_key = $1", entity_key)
        await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", entity_key)
        await admin.execute("DELETE FROM meta.entity WHERE key = $1", entity_key)
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(admin, user_id)
        compiler.invalidate_all_cached()


async def _compile(tenant_id: UUID, user_id: UUID, entity_key: str) -> Any:
    async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as tx:
        return await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)


@pytest.mark.db
async def test_upgrade_keeps_live_customizations_and_flags_orphans(
    admin: asyncpg.Connection,
    scratch_module: dict[str, Any],
    _pool_teardown: None,
) -> None:
    tenant_id = scratch_module["tenant_id"]
    user_id = scratch_module["user_id"]
    entity_key = scratch_module["entity_key"]

    document, _etag = await _compile(tenant_id, user_id, entity_key)
    assert {field.name for field in document.fields} >= {"title", "code", "priority", "x_note"}
    assert next(item for item in document.fields if item.name == "title").required is True

    # Upgrade to v2: the field and the kanban view are gone.
    await scratch_module["upgrade_to_v2"]()
    report = await refresh_orphan_flags(admin)
    orphaned = {(row["target"], row["kind"]) for row in report["orphaned"]}
    assert (entity_key, "property_override") in orphaned
    assert (scratch_module["kanban_key"], "view_patch") in orphaned
    assert len(report["orphaned"]) == 2
    assert any("priority" in row["reason"] for row in report["orphaned"])

    # The compiler skips the orphans: no crash, nothing applied elsewhere.
    v2_doc, _etag = await _compile(tenant_id, user_id, entity_key)
    assert {field.name for field in v2_doc.fields} == {"title", "code", "x_note"}
    assert next(item for item in v2_doc.fields if item.name == "title").required is True
    assert v2_doc.naming == {"series": "SCR-.#####", "gap_free": False}
    assert set(v2_doc.views) == {"form", "list"}

    # Loosening attempts are rejected with a clear error naming the property.
    with pytest.raises(PatchError, match="permlevel"):
        check_tightening("permlevel", 2, 0, source="write:test")
    with pytest.raises(MetadataCompileError, match="permlevel"):
        compile_entity_document(
            entity={"key": entity_key, "module": "m", "is_active": True, "definition": "{}"},
            fields=[],
            entity_patches=[],
            customizations=[
                {
                    "id": "loose-1",
                    "kind": "property_override",
                    "payload": {"field": "title", "property": "permlevel", "value": -1},
                }
            ],
            views=[],
            version=1,
        )

    # Restoring the targets in v3 revives the orphans automatically.
    await scratch_module["upgrade_to_v3"]()
    report = await refresh_orphan_flags(admin)
    assert len(report["revived"]) == 2
    assert report["orphaned"] == []
    final_doc, _etag = await _compile(tenant_id, user_id, entity_key)
    assert {field.name for field in final_doc.fields} == {
        "title",
        "code",
        "priority",
        "x_note",
    }
    assert next(item for item in final_doc.fields if item.name == "priority").label == "Prio"
    assert set(final_doc.views) == {"form", "list", "kanban"}
    assert _is_hidden(final_doc.views["kanban"].layout, "k_title")


@pytest.mark.db
async def test_permission_ceiling_holds_for_tenant_rules(
    admin: asyncpg.Connection,
    scratch_module: dict[str, Any],
    _pool_teardown: None,
) -> None:
    from erp_core.permissions import PermissionStore

    tenant_id = scratch_module["tenant_id"]
    user_id = scratch_module["user_id"]
    entity_key = scratch_module["entity_key"]
    async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as tx:
        bundle = await PermissionStore().for_entity(
            tx.connection, tenant_id=tenant_id, entity_key=entity_key
        )
    grants = {row.rights for row in bundle.permissions if row.role == "Tenant Admin"}
    assert frozenset({"read"}) in grants
    # The tenant asked for read-only (a subset of the grant): accepted, and
    # the write-time ceiling check rejects anything above the module grant.
    with pytest.raises(errors.ValidationError, match="write"):
        check_permission_ceiling(
            frozenset({"read"}),
            frozenset({"read", "write"}),
            entity_key=entity_key,
            role="Tenant Admin",
            source="test",
        )
    assert len(bundle.record_rules) == 1


@pytest.mark.db
async def test_a_lock_on_a_field_from_a_module_patch_survives_upgrades(
    admin: asyncpg.Connection,
    scratch_module: dict[str, Any],
    _pool_teardown: None,
) -> None:
    """Field locks must not fall away while the field exists (#424).

    A field a module patch adds is not in ``meta.field``, so an upgrade took
    the override for orphaned and the field opened. The same held for a lock
    flagged while its module was off for the tenant and on again since.
    """
    tenant_id, entity_key = scratch_module["tenant_id"], scratch_module["entity_key"]
    user_id, module = scratch_module["user_id"], scratch_module["module"]
    await admin.execute(
        "INSERT INTO meta.patch (module, target, kind, payload) VALUES ($1, $2, 'entity_patch',"
        " $3::jsonb)",
        module,
        entity_key,
        json.dumps({"add_fields": [{"name": "limit", "type": "decimal", "label": "Limit"}]}),
    )
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'property_override', $3::jsonb)",
        tenant_id,
        entity_key,
        json.dumps({"field": "limit", "property": "read_only", "value": True}),
    )

    async def enable(state: str) -> None:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, $3)"
            " ON CONFLICT (tenant_id, module) DO UPDATE SET state = $3",
            tenant_id,
            module,
            state,
        )
        compiler.invalidate_all_cached()

    async def locked() -> bool | None:
        document, _ = await _compile(tenant_id, user_id, entity_key)
        return next((f.read_only for f in document.fields if f.name == "limit"), None)

    try:
        await enable("enabled")
        report = await refresh_orphan_flags(admin)
        assert [row for row in report["orphaned"] if row["tenant_id"] == str(tenant_id)] == []
        assert await locked() is True

        await enable("disabled")
        report = await refresh_orphan_flags(admin)
        assert [row["kind"] for row in report["orphaned"]] == ["property_override"]
        assert await locked() is None
        await enable("enabled")
        assert await locked() is True  # flagged still, but its field is back
    finally:
        await admin.execute("DELETE FROM meta.patch WHERE target = $1", entity_key)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
