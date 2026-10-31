"""Tests for the compiled metadata endpoint backend (issue #9, ARCH §7.5, §12).

Pure unit tests cover the document compiler; database tests (``@pytest.mark.db``)
exercise the cached fetch against the shared local database with per-test
tenants and entity rows that are deleted afterwards.
"""

from __future__ import annotations

import json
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
    CompiledEntity,
    CompiledView,
    compile_entity_document,
    compute_etag,
    customization_fingerprint,
    get_compiled_entity,
    invalidate_all_cached,
)

# No module-level marker: unit tests below are DB-free, db tests mark themselves.


def _entity_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "key": "crm.Customer",
        "module": "crm",
        "table_name": "crm.customer",
        "label": "Customer",
        "is_child": False,
        "is_submittable": False,
        "naming_rule": None,
        "title_field": "customer_name",
        "search_fields": ["customer_name", "email"],
        "track_changes": True,
        "definition": json.dumps(
            {
                "entity": "Customer",
                "module": "crm",
                "table": "crm.customer",
                "label": "Customer",
                "fields": [
                    {"name": "customer_name", "type": "data"},
                    {"name": "account_manager", "type": "link", "target": "core.User"},
                ],
            }
        ),
        "is_active": True,
    }
    row.update(overrides)
    return row


def _field_row(fieldname: str, fieldtype: str = "data", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "entity_key": "crm.Customer",
        "fieldname": fieldname,
        "module": "crm",
        "fieldtype": fieldtype,
        "label": fieldname.replace("_", " ").title(),
        "storage": "column",
        "options": None,
        "required": fieldname == "customer_name",
        "read_only": False,
        "unique_field": False,
        "default_val": None,
        "depends_on": None,
        "permlevel": 0,
        "in_list_view": fieldname == "customer_name",
        "in_filter": False,
    }
    row.update(overrides)
    return row


def _base_rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return (
        [_field_row("customer_name"), _field_row("email")],
        [],
    )


def _compile(**overrides: Any) -> CompiledEntity:
    fields, _ = _base_rows()
    params: dict[str, Any] = {
        "entity": _entity_row(),
        "fields": fields,
        "entity_patches": [],
        "customizations": [],
        "views": [],
        "version": 7,
    }
    params.update(overrides)
    return compile_entity_document(**params)


def _layout_field_names(view: CompiledView) -> list[str]:
    """Field names referenced by a synthesized layout (narrowed for mypy)."""
    names: list[str] = []
    for node in view.layout:
        children = node.get("children")
        if not isinstance(children, list):
            continue
        for child in children:
            if not isinstance(child, dict):
                continue
            ref = child.get("field")
            if not isinstance(ref, dict):
                continue
            name = ref.get("field")
            if isinstance(name, str):
                names.append(name)
    return names


def test_compiles_base_fields_with_entity_properties() -> None:
    document = _compile()

    assert document.key == "crm.Customer"
    assert document.module == "crm"
    assert document.table == "crm.customer"
    assert document.metadata_version == 7
    assert [field.name for field in document.fields] == ["customer_name", "email"]
    assert document.fields[0].required is True
    assert document.fields[0].storage == "column"
    assert document.fields[0].module == "crm"
    assert document.search_fields == ["customer_name", "email"]


def test_synthesizes_form_and_list_views() -> None:
    document = _compile()

    form = document.views["form"]
    assert form.key == "crm.Customer.form"
    assert _layout_field_names(form) == ["customer_name", "email"]
    assert _layout_field_names(document.views["list"]) == ["customer_name"]


def test_stored_views_win_over_synthesized_ones() -> None:
    layout = [{"tab": {"id": "tab_main"}, "children": []}]
    document = _compile(views=[{"key": "crm.Customer.form", "view_type": "form", "layout": layout}])

    assert document.views["form"].layout == layout
    assert "list" in document.views  # the missing one is still synthesized


def test_applies_module_entity_patches() -> None:
    document = _compile(
        entity_patches=[
            {
                "module": "loyalty",
                "payload": {
                    "target": "crm.Customer",
                    "add_fields": [{"name": "loyalty_tier", "type": "select"}],
                    "modify_fields": [{"name": "email", "required": True}],
                },
            }
        ]
    )

    names = [field.name for field in document.fields]
    assert names == ["customer_name", "email", "loyalty_tier"]
    patched = next(field for field in document.fields if field.name == "loyalty_tier")
    assert patched.module == "loyalty"
    assert patched.storage == "column"
    email = next(field for field in document.fields if field.name == "email")
    assert email.required is True


def test_appends_custom_fields_with_custom_storage() -> None:
    document = _compile(
        customizations=[
            {
                "id": "cust-1",
                "target": "crm.Customer",
                "kind": "custom_field",
                "payload": {"name": "nickname", "type": "data", "in_list_view": True},
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ]
    )

    custom = next(field for field in document.fields if field.name == "nickname")
    assert custom.storage == "custom"
    assert custom.module == "tenant"
    assert custom.in_list_view is True
    assert "nickname" in _layout_field_names(document.views["form"])


def test_injects_custom_fields_into_stored_layouts() -> None:
    form_layout = [
        {
            "section": {"id": "sec_main", "columns": 2},
            "children": [{"field": {"id": "f_customer_name", "field": "customer_name"}}],
        }
    ]
    list_layout = [
        {
            "table": {"id": "tbl_main"},
            "children": [{"column": {"id": "c_customer_name", "field": "customer_name"}}],
        }
    ]
    document = _compile(
        customizations=[
            {
                "id": "cust-4",
                "target": "crm.Customer",
                "kind": "custom_field",
                "payload": {"name": "loyalty_tier", "type": "select", "in_list_view": True},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "cust-5",
                "target": "crm.Customer",
                "kind": "custom_field",
                "payload": {"name": "internal_note", "type": "text"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
        ],
        views=[
            {"key": "crm.Customer.form", "view_type": "form", "layout": form_layout},
            {"key": "crm.Customer.list", "view_type": "list", "layout": list_layout},
        ],
    )

    assert _layout_field_names(document.views["form"]) == [
        "customer_name",
        "loyalty_tier",
        "internal_note",
    ]
    table_children = document.views["list"].layout[0].get("children")
    assert isinstance(table_children, list)
    columns: list[str] = []
    for child in table_children:
        if not isinstance(child, dict):
            continue
        ref = child.get("column")
        if not isinstance(ref, dict):
            continue
        name = ref.get("field")
        if isinstance(name, str):
            columns.append(name)
    assert columns == ["customer_name", "loyalty_tier"]


def test_ignores_non_custom_field_customization_kinds() -> None:
    document = _compile(
        customizations=[
            {
                "id": "cust-2",
                "target": "crm.Customer",
                "kind": "property_override",
                "payload": {"field": "email", "label": "E-mail"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ]
    )

    assert [field.name for field in document.fields] == ["customer_name", "email"]


def test_unknown_or_inactive_entity_is_not_found() -> None:
    with pytest.raises(errors.NotFound):
        _compile(entity={})
    with pytest.raises(errors.NotFound):
        _compile(entity=_entity_row(is_active=False))


def test_custom_field_collision_is_a_validation_error() -> None:
    with pytest.raises(errors.ValidationError, match="already exists"):
        _compile(
            customizations=[
                {
                    "id": "cust-3",
                    "target": "crm.Customer",
                    "kind": "custom_field",
                    "payload": {"name": "email", "type": "data"},
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ]
        )


def test_custom_field_with_unknown_type_is_a_validation_error() -> None:
    with pytest.raises(errors.ValidationError, match="unknown type"):
        _compile(
            customizations=[
                {
                    "id": "cust-4",
                    "target": "crm.Customer",
                    "kind": "custom_field",
                    "payload": {"name": "nickname", "type": "telepathy"},
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ]
        )


def test_fingerprint_and_etag_track_customization_state() -> None:
    empty = customization_fingerprint([])
    assert compute_etag(version=7, fingerprint=empty) == f'"7:{empty}"'

    customization = {
        "id": "cust-5",
        "target": "crm.Customer",
        "kind": "custom_field",
        "payload": {"name": "nickname", "type": "data"},
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    changed = customization_fingerprint([customization])
    assert changed != empty
    assert compute_etag(version=7, fingerprint=changed) != compute_etag(
        version=7, fingerprint=empty
    )
    assert compute_etag(version=7, fingerprint=changed) != compute_etag(
        version=8, fingerprint=changed
    )
    assert customization_fingerprint([dict(customization)]) == changed


def test_cache_invalidation_helpers_evict() -> None:
    invalidate_all_cached()
    assert compiler.invalidate_cached_entity(tenant_id="t", entity_key="e") == 0
    assert invalidate_all_cached() == 0


# ---------------------------------------------------------------------------
# Database tests: cached fetch, tenant isolation, unknown entities.
# ---------------------------------------------------------------------------

ADMIN_DSN = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"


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
        invalidate_all_cached()
        await close_pool()


async def _make_member(admin: asyncpg.Connection, tag: str) -> tuple[UUID, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"meta9-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Meta9 {tag}",
        f"m9-{tag}-{tenant_id.hex[:12]}",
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


@pytest_asyncio.fixture
async def meta_seed(admin: asyncpg.Connection) -> AsyncIterator[dict[str, Any]]:
    """An isolated entity plus two member tenants; everything is cleaned up."""
    tenant_a, user_a = await _make_member(admin, "a")
    tenant_b, user_b = await _make_member(admin, "b")
    suffix = uuid.uuid4().hex[:10]
    entity_key = f"test.MetaWidget{suffix}"
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, definition)"
        " VALUES ($1, $2, $3, $4, $5::jsonb)",
        entity_key,
        "test",
        "test.widget",
        "Widget",
        json.dumps({"entity": "Widget", "fields": [{"name": "title", "type": "data"}]}),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label)"
        " VALUES ($1, $2, $3, $4, $5)",
        entity_key,
        "title",
        "test",
        "data",
        "Title",
    )
    state: dict[str, Any] = {
        "tenant_a": tenant_a,
        "user_a": user_a,
        "tenant_b": tenant_b,
        "user_b": user_b,
        "entity_key": entity_key,
    }
    try:
        yield state
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE target = $1", entity_key)
        await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", entity_key)
        await admin.execute("DELETE FROM meta.entity WHERE key = $1", entity_key)
        for tenant_id, user_id in ((tenant_a, user_a), (tenant_b, user_b)):
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            # Last: the audit triggers on role/user_role fire during teardown,
            # so their rows are cleaned up here too.
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)


@pytest.mark.db
async def test_db_compiles_seeded_entity(meta_seed: dict[str, Any], _pool_teardown: None) -> None:
    async with engine_transaction_for(
        user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
    ) as tx:
        document, etag = await get_compiled_entity(
            tx, tenant_id=meta_seed["tenant_a"], entity_key=meta_seed["entity_key"]
        )

    assert document.key == meta_seed["entity_key"]
    assert [field.name for field in document.fields] == ["title"]
    assert set(document.views) == {"form", "list"}
    assert etag.startswith(f'"{document.metadata_version}:')


@pytest.mark.db
async def test_db_second_read_hits_cache(meta_seed: dict[str, Any], _pool_teardown: None) -> None:
    async with engine_transaction_for(
        user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
    ) as tx:
        first, first_etag = await get_compiled_entity(
            tx, tenant_id=meta_seed["tenant_a"], entity_key=meta_seed["entity_key"]
        )
        second, second_etag = await get_compiled_entity(
            tx, tenant_id=meta_seed["tenant_a"], entity_key=meta_seed["entity_key"]
        )

    assert second is first
    assert second_etag == first_etag


@pytest.mark.db
async def test_db_tenant_customization_is_isolated(
    meta_seed: dict[str, Any], admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'custom_field', $3::jsonb)",
        meta_seed["tenant_a"],
        meta_seed["entity_key"],
        json.dumps({"name": "color", "type": "data", "label": "Color"}),
    )
    try:
        async with engine_transaction_for(
            user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
        ) as tx:
            document_a, etag_a = await get_compiled_entity(
                tx, tenant_id=meta_seed["tenant_a"], entity_key=meta_seed["entity_key"]
            )
        async with engine_transaction_for(
            user_id=str(meta_seed["user_b"]), tenant_id=str(meta_seed["tenant_b"])
        ) as tx:
            document_b, etag_b = await get_compiled_entity(
                tx, tenant_id=meta_seed["tenant_b"], entity_key=meta_seed["entity_key"]
            )
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE target = $1", meta_seed["entity_key"]
        )
        invalidate_all_cached()

    assert [field.name for field in document_a.fields] == ["title", "color"]
    assert [field.name for field in document_b.fields] == ["title"]
    assert etag_a != etag_b


@pytest.mark.db
async def test_db_unknown_entity_is_not_found(
    meta_seed: dict[str, Any], _pool_teardown: None
) -> None:
    async with engine_transaction_for(
        user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
    ) as tx:
        with pytest.raises(errors.NotFound):
            await get_compiled_entity(
                tx, tenant_id=meta_seed["tenant_a"], entity_key="test.NoSuchThing"
            )


def _table_rows() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    parent = _entity_row(
        definition=json.dumps(
            {
                "entity": "Order",
                "fields": [
                    {"name": "title", "type": "data"},
                    {"name": "lines", "type": "table", "target": "t24.OrderLine"},
                ],
            }
        )
    )
    fields = [
        _field_row("title"),
        _field_row("lines", "table", storage="virtual"),
    ]
    return parent, fields


def test_table_field_options_gain_child_columns() -> None:
    """Child columns enrich the parent ``table`` field's options (§7.2)."""
    parent, fields = _table_rows()
    document = compile_entity_document(
        entity=parent,
        fields=fields,
        entity_patches=[],
        customizations=[],
        views=[],
        version=7,
        child_columns={
            "t24.OrderLine": [
                {
                    "name": "item_code",
                    "type": "data",
                    "label": "Item",
                    "required": True,
                    "read_only": False,
                },
                {
                    "name": "qty",
                    "type": "int",
                    "label": "Qty",
                    "required": False,
                    "read_only": False,
                },
            ]
        },
    )
    lines = next(field for field in document.fields if field.name == "lines")
    assert lines.type == "table"
    assert lines.target == "t24.OrderLine"
    assert lines.options is not None
    assert lines.options["fields"] == [
        {
            "name": "item_code",
            "type": "data",
            "label": "Item",
            "required": True,
            "read_only": False,
        },
        {"name": "qty", "type": "int", "label": "Qty", "required": False, "read_only": False},
    ]
    # A table field with no known child keeps its options untouched.
    assert document.fields[0].options is None


def test_table_field_without_child_columns_has_no_row_schema() -> None:
    parent, fields = _table_rows()
    document = compile_entity_document(
        entity=parent,
        fields=fields,
        entity_patches=[],
        customizations=[],
        views=[],
        version=7,
    )
    lines = next(field for field in document.fields if field.name == "lines")
    assert lines.options is None


def test_is_child_propagates_to_compiled_entity() -> None:
    document = _compile()
    assert document.is_child is False
    child = compile_entity_document(
        entity=_entity_row(is_child=True),
        fields=_base_rows()[0],
        entity_patches=[],
        customizations=[],
        views=[],
        version=7,
    )
    assert child.is_child is True
