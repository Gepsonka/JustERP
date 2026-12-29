"""Tests for the compiled metadata endpoint backend (issue #9, ARCH §7.5, §12).

Pure unit tests cover the document compiler; database tests (``@pytest.mark.db``)
exercise the cached fetch against the shared local database with per-test
tenants and entity rows that are deleted afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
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
from erp_core.data import insert
from erp_core.db import close_pool, engine_transaction_for
from erp_core.metadata import compiler
from erp_core.metadata.compiler import (
    CompiledEntity,
    CompiledView,
    MetadataCompileError,
    _in_file_order,
    _row_columns,
    compile_entity_document,
    compute_etag,
    customization_fingerprint,
    get_compiled_entity,
    invalidate_all_cached,
    set_module_order,
    sql_column_map,
)
from erp_core.metadata.sync import PATCH
from erp_core.testing import create_identity_user, delete_identity_user

# No module-level marker: unit tests below are DB-free, db tests mark themselves.


def _entity_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "key": "test.Widget",
        "module": "test",
        "table_name": "test.widget",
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
                "module": "test",
                "table": "test.widget",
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
        "entity_key": "test.Widget",
        "fieldname": fieldname,
        "module": "test",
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

    assert document.key == "test.Widget"
    assert document.module == "test"
    assert document.table == "test.widget"
    assert document.metadata_version == 7
    assert [field.name for field in document.fields] == ["customer_name", "email"]
    assert document.fields[0].required is True
    assert document.fields[0].storage == "column"
    assert document.fields[0].module == "test"
    assert document.search_fields == ["customer_name", "email"]


def test_synthesizes_form_and_list_views() -> None:
    document = _compile()

    form = document.views["form"]
    assert form.key == "test.Widget.form"
    assert _layout_field_names(form) == ["customer_name", "email"]
    assert _layout_field_names(document.views["list"]) == ["customer_name"]


def test_stored_views_win_over_synthesized_ones() -> None:
    layout = [{"tab": {"id": "tab_main"}, "children": []}]
    document = _compile(views=[{"key": "test.Widget.form", "view_type": "form", "layout": layout}])

    assert document.views["form"].layout == layout
    assert "list" in document.views  # the missing one is still synthesized


def test_applies_module_entity_patches() -> None:
    document = _compile(
        entity_patches=[
            {
                "module": "loyalty",
                "payload": {
                    "target": "test.Widget",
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


def test_restores_ignore_user_permissions_from_definition() -> None:
    fields = [_field_row("customer_name"), _field_row("account_manager", "link")]
    entity = _entity_row(
        definition=json.dumps(
            {
                "entity": "Customer",
                "fields": [
                    {"name": "customer_name", "type": "data"},
                    {
                        "name": "account_manager",
                        "type": "link",
                        "target": "core.User",
                        "ignore_user_permissions": True,
                    },
                ],
            }
        )
    )
    document = _compile(entity=entity, fields=fields)

    manager = next(field for field in document.fields if field.name == "account_manager")
    assert manager.target == "core.User"
    assert manager.ignore_user_permissions is True
    plain = next(field for field in document.fields if field.name == "customer_name")
    assert plain.ignore_user_permissions is False


def test_appends_custom_fields_with_custom_storage() -> None:
    document = _compile(
        customizations=[
            {
                "id": "cust-1",
                "target": "test.Widget",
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


def _custom(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "cust-1",
        "target": "test.Widget",
        "kind": "custom_field",
        "payload": payload,
        "updated_at": "2026-01-01T00:00:00+00:00",
    }


@pytest.mark.parametrize(
    ("stored", "options"),
    [
        ({"description": "Pick one."}, {"help": "Pick one."}),
        # What the dialog saves wins over a module-style help text from a file.
        ({"description": "New", "options": {"help": "Old"}}, {"help": "New"}),
        ({"options": {"help": "From a file"}}, {"help": "From a file"}),
        ({"description": "   "}, None),
        ({"description": None}, None),
    ],
)
def test_a_custom_field_has_its_help_text_where_a_module_field_has_it(
    stored: dict[str, Any], options: dict[str, str] | None
) -> None:
    payload = {"name": "nickname", "type": "data", **stored}
    document = _compile(customizations=[_custom(payload)])

    nickname = next(field for field in document.fields if field.name == "nickname")
    assert nickname.options == options


@pytest.mark.parametrize(
    ("stored", "ignored"), [({"ignore_user_permissions": True}, True), ({}, False)]
)
def test_a_custom_link_field_can_opt_out_of_user_permissions(
    stored: dict[str, Any], ignored: bool
) -> None:
    payload = {"name": "manager", "type": "link", "target": "core.User", **stored}
    document = _compile(customizations=[_custom(payload)])

    manager = next(field for field in document.fields if field.name == "manager")
    assert manager.ignore_user_permissions is ignored


def test_a_custom_field_opt_out_must_be_true_or_false() -> None:
    payload = {"name": "manager", "type": "link", "ignore_user_permissions": "no"}
    with pytest.raises(errors.ValidationError, match="ignore_user_permissions"):
        _compile(customizations=[_custom(payload)])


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
                "target": "test.Widget",
                "kind": "custom_field",
                "payload": {"name": "loyalty_tier", "type": "select", "in_list_view": True},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "cust-5",
                "target": "test.Widget",
                "kind": "custom_field",
                "payload": {"name": "internal_note", "type": "text"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
        ],
        views=[
            {"key": "test.Widget.form", "view_type": "form", "layout": form_layout},
            {"key": "test.Widget.list", "view_type": "list", "layout": list_layout},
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


def test_ignores_customization_kinds_without_a_consumer() -> None:
    document = _compile(
        customizations=[
            {
                "id": "cust-2",
                "target": "test.Widget",
                "kind": "theme",
                "payload": {"primary": "#ff0000"},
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
                    "target": "test.Widget",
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
                    "target": "test.Widget",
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
        "target": "test.Widget",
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
# Layer combinations: base, module patches, tenant customizations (issue #15).
# ---------------------------------------------------------------------------


def test_two_patches_apply_in_dependency_order() -> None:
    document = _compile(
        entity_patches=[
            {
                "module": "core",
                "payload": {"add_fields": [{"name": "core_flag", "type": "check"}]},
            },
            {
                "module": "test",
                "payload": {"add_fields": [{"name": "test_flag", "type": "check"}]},
            },
        ],
        module_order=["core", "test"],
    )

    assert [field.name for field in document.fields][2:] == ["core_flag", "test_flag"]


def test_patch_sequence_violation_is_a_layer_error() -> None:
    with pytest.raises(MetadataCompileError) as excinfo:
        _compile(
            entity_patches=[
                {
                    "module": "test",
                    "payload": {"add_fields": [{"name": "test_flag", "type": "check"}]},
                },
                {
                    "module": "core",
                    "payload": {"add_fields": [{"name": "core_flag", "type": "check"}]},
                },
            ],
            module_order=["core", "test"],
        )

    assert excinfo.value.entity_key == "test.Widget"
    assert excinfo.value.layer == "module-patch:core"
    assert "test.Widget" in str(excinfo.value)
    assert "module-patch:core" in str(excinfo.value)


def test_patch_targeting_a_missing_field_is_a_layer_error() -> None:
    with pytest.raises(MetadataCompileError) as excinfo:
        _compile(
            entity_patches=[
                {
                    "module": "loyalty",
                    "payload": {"modify_fields": [{"name": "nope", "label": "Nope"}]},
                }
            ]
        )

    assert excinfo.value.entity_key == "test.Widget"
    assert excinfo.value.layer == "module-patch:loyalty"


def test_patch_from_unknown_module_is_a_layer_error() -> None:
    with pytest.raises(MetadataCompileError) as excinfo:
        _compile(
            entity_patches=[
                {
                    "module": "loyalty",
                    "payload": {"add_fields": [{"name": "x_flag", "type": "check"}]},
                }
            ],
            module_order=["core"],
        )

    assert excinfo.value.layer == "module-order"


def test_set_module_order_global_applies_to_compilation() -> None:
    set_module_order(["loyalty", "test"])
    try:
        document = _compile(
            entity_patches=[
                {
                    "module": "loyalty",
                    "payload": {"add_fields": [{"name": "x_flag", "type": "check"}]},
                }
            ]
        )
    finally:
        set_module_order(None)

    assert "x_flag" in [field.name for field in document.fields]


def test_base_patch_and_customization_combine() -> None:
    document = _compile(
        entity_patches=[
            {
                "module": "loyalty",
                "payload": {"add_fields": [{"name": "tier", "type": "data"}]},
            }
        ],
        customizations=[
            {
                "id": "cust-10",
                "target": "test.Widget",
                "kind": "custom_field",
                "payload": {"name": "nickname", "type": "data"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "cust-11",
                "target": "test.Widget",
                "kind": "property_override",
                "payload": {
                    "field": "tier",
                    "property": "label",
                    "value": "Tier (tenant)",
                },
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
        ],
    )

    names = [field.name for field in document.fields]
    assert names == ["customer_name", "email", "tier", "nickname"]
    tier = next(field for field in document.fields if field.name == "tier")
    assert tier.label == "Tier (tenant)"
    assert tier.module == "loyalty"
    nickname = next(field for field in document.fields if field.name == "nickname")
    assert nickname.storage == "custom"


def test_property_override_tightens_and_retitles() -> None:
    document = _compile(
        customizations=[
            {
                "id": "cust-20",
                "target": "test.Widget",
                "kind": "property_override",
                "payload": {"field": "email", "property": "label", "value": "E-mail"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "cust-21",
                "target": "test.Widget",
                "kind": "property_override",
                "payload": {"field": "email", "property": "required", "value": True},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "cust-22",
                "target": "test.Widget",
                "kind": "property_override",
                "payload": {"property": "label", "value": "Client"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
        ]
    )

    email = next(field for field in document.fields if field.name == "email")
    assert email.label == "E-mail"
    assert email.required is True
    assert document.label == "Client"


def test_property_override_rejects_loosening_unknown_and_structural() -> None:
    with pytest.raises(MetadataCompileError) as loosening:
        _compile(
            customizations=[
                {
                    "id": "cust-30",
                    "target": "test.Widget",
                    "kind": "property_override",
                    "payload": {
                        "field": "customer_name",
                        "property": "required",
                        "value": False,
                    },
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ]
        )
    assert loosening.value.layer == "customization:property_override"

    with pytest.raises(MetadataCompileError, match="unknown field"):
        _compile(
            customizations=[
                {
                    "id": "cust-31",
                    "target": "test.Widget",
                    "kind": "property_override",
                    "payload": {"field": "nope", "property": "label", "value": "X"},
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ]
        )

    with pytest.raises(MetadataCompileError, match="structural"):
        _compile(
            customizations=[
                {
                    "id": "cust-32",
                    "target": "test.Widget",
                    "kind": "property_override",
                    "payload": {"field": "email", "property": "type", "value": "int"},
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ]
        )


def test_property_override_retargets_a_custom_field() -> None:
    document = _compile(
        customizations=[
            {
                "id": "cust-40",
                "target": "test.Widget",
                "kind": "property_override",
                "payload": {"field": "nickname", "property": "label", "value": "Nick"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "cust-41",
                "target": "test.Widget",
                "kind": "custom_field",
                "payload": {"name": "nickname", "type": "data"},
                "updated_at": "2026-01-02T00:00:00+00:00",
            },
        ]
    )

    nickname = next(field for field in document.fields if field.name == "nickname")
    assert nickname.label == "Nick"


def test_module_view_patch_retargets_the_layout() -> None:
    document = _compile(
        view_patches=[
            {
                "module": "loyalty",
                "target": "test.Widget.form",
                "payload": {"operations": [{"op": "hide", "ref": "f_email"}]},
            }
        ]
    )

    form_layout = document.views["form"].layout
    assert isinstance(form_layout, list)
    section = form_layout[0]
    assert isinstance(section, dict)
    children = section["children"]
    assert isinstance(children, list)
    email_ref = children[1]
    assert isinstance(email_ref, dict)
    email_node = email_ref["field"]
    assert isinstance(email_node, dict)
    assert email_node["hidden"] is True

    with pytest.raises(MetadataCompileError) as excinfo:
        _compile(
            view_patches=[
                {
                    "module": "loyalty",
                    "target": "test.Widget.calendar",
                    "payload": {"operations": [{"op": "hide", "ref": "f_email"}]},
                }
            ]
        )
    assert excinfo.value.layer == "module-patch:loyalty"


def test_tenant_view_patch_runs_after_module_layers() -> None:
    document = _compile(
        customizations=[
            {
                "id": "cust-50",
                "target": "test.Widget.form",
                "kind": "view_patch",
                "payload": [{"op": "remove", "ref": "f_customer_name"}],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ]
    )

    assert _layout_field_names(document.views["form"]) == ["email"]


def test_compile_is_deterministic_and_byte_identical() -> None:
    first = _compile(
        entity_patches=[
            {
                "module": "loyalty",
                "payload": {"add_fields": [{"name": "tier", "type": "data"}]},
            }
        ],
        customizations=[
            {
                "id": "cust-60",
                "target": "test.Widget",
                "kind": "custom_field",
                "payload": {"name": "nickname", "type": "data"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ],
    )
    second = _compile(
        entity_patches=[
            {
                "module": "loyalty",
                "payload": {"add_fields": [{"name": "tier", "type": "data"}]},
            }
        ],
        customizations=[
            {
                "id": "cust-60",
                "target": "test.Widget",
                "kind": "custom_field",
                "payload": {"name": "nickname", "type": "data"},
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ],
    )

    assert first.model_dump_json() == second.model_dump_json()
    assert compute_etag(version=7, fingerprint=customization_fingerprint([])) == (
        compute_etag(version=7, fingerprint=customization_fingerprint([]))
    )


def test_sql_column_map_splits_storage() -> None:
    parent, fields = _table_rows()
    document = compile_entity_document(
        entity=parent,
        fields=[*fields, _field_row("nickname", storage="custom")],
        entity_patches=[],
        customizations=[],
        views=[],
        version=7,
    )

    assert sql_column_map(document) == {
        "columns": ["title"],
        "custom": ["nickname"],
        "children": {"lines": "t24.OrderLine"},
    }


def test_compiled_fields_carry_the_zod_contract() -> None:
    """Every field carries what ``packages/engine-web`` builds Zod from."""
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
                    "name": "qty",
                    "type": "int",
                    "label": "Qty",
                    "required": False,
                    "read_only": False,
                }
            ]
        },
    )

    for field in document.fields:
        assert field.name
        assert field.type
        assert field.label
        assert isinstance(field.required, bool)
        assert isinstance(field.read_only, bool)
    lines = next(field for field in document.fields if field.name == "lines")
    assert isinstance(lines.options, dict)
    fields_option = lines.options["fields"]
    assert isinstance(fields_option, list)
    first_column = fields_option[0]
    assert isinstance(first_column, dict)
    assert first_column["name"] == "qty"


def test_listener_evicts_only_the_notified_scope() -> None:
    invalidate_all_cached()
    document = _compile()
    compiler._cache.put(("t1", "test.Widget", 7, "f"), (document, '"7:f"'), 1)
    compiler._cache.put(("t2", "test.Widget", 7, "f"), (document, '"7:f"'), 1)
    compiler._cache.put(("t1", "test.Order", 7, "f"), (document, '"7:f"'), 1)
    try:
        compiler._handle_notification(
            None,
            0,
            "meta_changed",
            json.dumps({"tenant_id": "t1", "entity_key": "test.Widget"}),
        )
        assert set(compiler._cache.keys()) == {
            ("t2", "test.Widget", 7, "f"),
            ("t1", "test.Order", 7, "f"),
        }
        # Legacy bare-module payloads (sync) evict everything.
        compiler._handle_notification(None, 0, "meta_changed", "test")
        assert len(compiler._cache) == 0
    finally:
        invalidate_all_cached()


async def test_burst_invalidations_coalesce_and_stay_bounded(monkeypatch: Any) -> None:
    invalidate_all_cached()
    document = _compile()
    compiler._cache.put(("t0", "test.Widget", 7, "f"), (document, '"7:f"'), 1)
    monkeypatch.setattr(compiler, "_PENDING_SCOPE_CAP", 4)
    try:
        for index in range(200):
            compiler._handle_notification(
                None,
                0,
                "meta_changed",
                json.dumps({"tenant_id": f"t-{index}", "entity_key": "e"}),
            )
        # The burst degraded to a full eviction instead of growing a queue.
        assert compiler._pending_all is True
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert compiler._pending_scopes == set()
        assert compiler._pending_all is False
        assert len(compiler._cache) == 0
    finally:
        invalidate_all_cached()


# ---------------------------------------------------------------------------
# Database tests: cached fetch, tenant isolation, unknown entities.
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
        invalidate_all_cached()
        await close_pool()


async def _make_member(admin: asyncpg.Connection, tag: str) -> tuple[UUID, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"meta9-{tag}-{user_id.hex}@test.example")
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
            # Last: the audit hooks on role/user_role fire during teardown,
            # so their rows are cleaned up here too.
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await delete_identity_user(admin, user_id)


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


def test_child_columns_follow_the_entity_file() -> None:
    """Rows arrive by name; a person fills them in as the file lists them (#414)."""
    file_order = ("item", "qty", "rate", "amount")
    rows = [_field_row(name) for name in ("added_later", "amount", "item", "qty", "rate")]
    entity = _entity_row(definition={"fields": [{"name": name} for name in file_order]})

    assert [row["fieldname"] for row in _in_file_order(entity, rows)] == [
        *file_order,
        "added_later",
    ]


def test_row_columns_carry_module_patches_and_tenant_changes() -> None:
    """The write path checks a row against the same compiled entity (#538)."""
    patch = {
        "id": "1",
        "module": "extra",
        "payload": {
            "add_fields": [{"name": "lot", "type": "data", "label": "Lot", "default": "A"}],
            "modify_fields": [{"name": "qty", "label": "Pieces", "required": True}],
        },
    }
    changes = [
        {"kind": "property_override", "payload": {"field": name, "property": prop, "value": value}}
        for name, prop, value in (("kind", "default", "Return"), ("lot", "required", True))
    ]
    document = _compile(
        entity=_entity_row(is_child=True),
        fields=[_field_row("qty", fieldtype="int"), _field_row("kind", default_val='"Sale"')],
        entity_patches=[patch],
        customizations=changes,
    )

    qty, kind, lot = _row_columns(document)

    assert qty == {
        "name": "qty",
        "type": "int",
        "label": "Pieces",
        "required": True,
        "read_only": False,
    }
    assert (kind["required"], kind["default"]) == (False, "Return")
    assert (lot["required"], lot["default"]) == (True, "A")


def test_a_module_patch_cannot_put_files_in_rows() -> None:
    patch = {
        "id": "1",
        "module": "extra",
        "payload": {"add_fields": [{"name": "scan", "type": "image", "label": "Scan"}]},
    }
    with pytest.raises(MetadataCompileError, match=r"\(scan\).*files belong to a document"):
        compile_entity_document(
            entity=_entity_row(is_child=True),
            fields=_base_rows()[0],
            entity_patches=[patch],
            customizations=[],
            views=[],
            version=7,
        )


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


# ---------------------------------------------------------------------------
# Database tests: dependency order, enablement, cross-process invalidation.
# ---------------------------------------------------------------------------


async def _wait_for(predicate: Any, *, timeout: float = 10.0) -> None:
    """Poll ``predicate`` until true; raises ``TimeoutError`` on expiry."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate() if asyncio.iscoroutinefunction(predicate) else predicate():
            return
        await asyncio.sleep(0.05)
    raise TimeoutError("condition not met within timeout")


@pytest.mark.db
async def test_db_storage_order_is_sorted_into_dependency_order(
    meta_seed: dict[str, Any], admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    """Patches apply in module order even when stored in the reverse."""
    entity_key = meta_seed["entity_key"]
    # The 'test' patch applies only for a tenant that enabled the module.
    await admin.execute(
        "INSERT INTO meta.installed_module (name, version, state)"
        " VALUES ('test', '0.1.0', 'installed')"
        " ON CONFLICT (name) DO UPDATE SET state = 'installed'"
    )
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 'test', 'enabled')",
        meta_seed["tenant_a"],
    )
    await admin.execute(
        "INSERT INTO meta.patch (module, target, kind, payload)"
        " VALUES ('test', $1, 'entity_patch', $2::jsonb)",
        entity_key,
        json.dumps({"modify_fields": [{"name": "title", "label": "Test"}]}),
    )
    await admin.execute(
        "INSERT INTO meta.patch (module, target, kind, payload)"
        " VALUES ('core', $1, 'entity_patch', $2::jsonb)",
        entity_key,
        json.dumps({"modify_fields": [{"name": "title", "label": "Core"}]}),
    )
    try:
        async with engine_transaction_for(
            user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
        ) as tx:
            document, _ = await get_compiled_entity(
                tx, tenant_id=meta_seed["tenant_a"], entity_key=entity_key
            )
    finally:
        await admin.execute("DELETE FROM meta.patch WHERE target = $1", entity_key)
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'test'",
            meta_seed["tenant_a"],
        )
        await admin.execute("DELETE FROM meta.installed_module WHERE name = 'test'")
        invalidate_all_cached()

    # Storage order was [test, core]; dependency order [core, test] wins.
    title = next(field for field in document.fields if field.name == "title")
    assert title.label == "Test"


@pytest.mark.db
async def test_db_disabled_module_patch_is_absent(
    meta_seed: dict[str, Any], admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    """Only the kernel's patches and those of the tenant's enabled modules apply."""
    entity_key = meta_seed["entity_key"]
    tenant_a = meta_seed["tenant_a"]
    tenant_b = meta_seed["tenant_b"]
    # A second installed module: tenant A has not enabled it (its patch must
    # be absent, with only a legacy ``core`` row), tenant B has.
    await admin.execute(
        "INSERT INTO meta.installed_module (name, version, state)"
        " VALUES ('test', '0.1.0', 'installed')"
        " ON CONFLICT (name) DO UPDATE SET state = 'installed'"
    )
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 'core', 'enabled')",
        tenant_a,
    )
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 'test', 'enabled')",
        tenant_b,
    )
    await admin.execute(
        "INSERT INTO meta.patch (module, target, kind, payload)"
        " VALUES ('core', $1, 'entity_patch', $2::jsonb)",
        entity_key,
        json.dumps({"add_fields": [{"name": "core_extra", "type": "data"}]}),
    )
    await admin.execute(
        "INSERT INTO meta.patch (module, target, kind, payload)"
        " VALUES ('test', $1, 'entity_patch', $2::jsonb)",
        entity_key,
        json.dumps({"add_fields": [{"name": "test_extra", "type": "data"}]}),
    )
    try:
        async with engine_transaction_for(
            user_id=str(meta_seed["user_a"]), tenant_id=str(tenant_a)
        ) as tx:
            scoped, _ = await get_compiled_entity(tx, tenant_id=tenant_a, entity_key=entity_key)
        async with engine_transaction_for(
            user_id=str(meta_seed["user_b"]), tenant_id=str(meta_seed["tenant_b"])
        ) as tx:
            enabled_test, _ = await get_compiled_entity(
                tx, tenant_id=tenant_b, entity_key=entity_key
            )
    finally:
        await admin.execute("DELETE FROM meta.patch WHERE target = $1", entity_key)
        await admin.execute("DELETE FROM meta.installed_module WHERE name = 'test'")
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = ANY($1)",
            [tenant_a, tenant_b],
        )
        invalidate_all_cached()

    assert [field.name for field in scoped.fields] == ["title", "core_extra"]
    assert [field.name for field in enabled_test.fields] == [
        "title",
        "core_extra",
        "test_extra",
    ]


@pytest.mark.db
async def test_db_tenant_with_and_without_customization_differ(
    meta_seed: dict[str, Any], admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    """Same input compiles byte-identical; a customization changes output."""
    entity_key = meta_seed["entity_key"]
    async with engine_transaction_for(
        user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
    ) as tx:
        plain, _ = await get_compiled_entity(
            tx, tenant_id=meta_seed["tenant_a"], entity_key=entity_key
        )
        repeat, _ = await get_compiled_entity(
            tx, tenant_id=meta_seed["tenant_a"], entity_key=entity_key
        )
    assert plain.model_dump_json() == repeat.model_dump_json()

    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'custom_field', $3::jsonb)",
        meta_seed["tenant_a"],
        entity_key,
        json.dumps({"name": "color", "type": "data", "label": "Color"}),
    )
    try:
        async with engine_transaction_for(
            user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
        ) as tx:
            customized, _ = await get_compiled_entity(
                tx, tenant_id=meta_seed["tenant_a"], entity_key=entity_key
            )
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE target = $1", entity_key)
        invalidate_all_cached()

    assert customized.model_dump_json() != plain.model_dump_json()
    assert [field.name for field in customized.fields] == ["title", "color"]


@pytest.mark.db
async def test_db_cross_process_patch_invalidates(
    meta_seed: dict[str, Any], admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    """A patch write on one connection evicts a second app cache quickly.

    The patch lands in no cache key (unlike the version and the tenant
    fingerprint, which are re-read on every fetch), so without the
    ``meta_changed`` publish plus listener the second cache would serve
    the stale document until restart.
    """
    import time

    entity_key = meta_seed["entity_key"]
    tenant_a = meta_seed["tenant_a"]
    connects_before = compiler._listener_connects
    listener = await compiler.start_meta_invalidation_listener()
    assert listener is not None
    try:
        await _wait_for(lambda: compiler._listener_connects > connects_before)

        async def _names() -> list[str]:
            async with engine_transaction_for(
                user_id=str(meta_seed["user_a"]), tenant_id=str(tenant_a)
            ) as tx:
                document, _ = await get_compiled_entity(
                    tx, tenant_id=tenant_a, entity_key=entity_key
                )
            return [field.name for field in document.fields]

        assert await _names() == ["title"]
        started = time.monotonic()
        # Through the write layer: its after-write hook publishes
        # ``meta_changed`` once the write commits (no trigger, #361).
        await insert(
            admin,
            PATCH,
            {
                "module": "core",
                "target": entity_key,
                "kind": "entity_patch",
                "payload": json.dumps({"add_fields": [{"name": "live_field", "type": "data"}]}),
            },
        )
        while await _names() != ["title", "live_field"]:
            if time.monotonic() - started > 5.0:
                raise TimeoutError("second cache never saw the patch")
            await asyncio.sleep(0.05)
        elapsed = time.monotonic() - started
    finally:
        await admin.execute("DELETE FROM meta.patch WHERE target = $1", entity_key)
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener
        invalidate_all_cached()

    assert elapsed < 5.0


@pytest.mark.db
async def test_db_reconnect_clears_the_cache(
    meta_seed: dict[str, Any], admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    """A forced reconnect evicts everything (missed NOTIFYs are assumed)."""
    entity_key = meta_seed["entity_key"]
    connects_before = compiler._listener_connects
    listener = await compiler.start_meta_invalidation_listener()
    assert listener is not None
    try:
        await _wait_for(lambda: compiler._listener_connects > connects_before)
        async with engine_transaction_for(
            user_id=str(meta_seed["user_a"]), tenant_id=str(meta_seed["tenant_a"])
        ) as tx:
            await get_compiled_entity(tx, tenant_id=meta_seed["tenant_a"], entity_key=entity_key)
        assert len(compiler._cache) > 0
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE application_name = 'justerp-meta-listener'"
            " AND pid <> pg_backend_pid()"
        )
        await _wait_for(
            lambda: compiler._listener_connects > connects_before + 1 and len(compiler._cache) == 0
        )
    finally:
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener
        invalidate_all_cached()


def test_singleton_compiles_fixed_series_and_flag() -> None:
    document = _compile(
        entity=_entity_row(
            is_singleton=True,
            naming_rule=json.dumps({"series": "APP-SETTINGS"}),
        )
    )
    assert document.singleton is True
    assert document.naming == {"series": "APP-SETTINGS", "gap_free": False}


def test_singleton_without_naming_compiles_to_none() -> None:
    document = _compile(entity=_entity_row(is_singleton=True))
    assert document.singleton is True
    assert document.naming is None


def test_singleton_child_is_a_layer_error() -> None:
    with pytest.raises(MetadataCompileError, match="cannot be a child"):
        _compile(entity=_entity_row(is_singleton=True, is_child=True))


def test_singleton_counter_series_is_a_layer_error() -> None:
    with pytest.raises(MetadataCompileError, match="fixed naming series"):
        _compile(
            entity=_entity_row(
                is_singleton=True,
                naming_rule=json.dumps({"series": "SET-.#####"}),
            )
        )


def test_singleton_naming_override_is_a_layer_error() -> None:
    with pytest.raises(MetadataCompileError, match="naming_override"):
        _compile(
            entity=_entity_row(
                is_singleton=True,
                naming_rule=json.dumps({"series": "APP-SETTINGS"}),
            ),
            customizations=[
                {
                    "id": "cust-single",
                    "target": "crm.Customer",
                    "kind": "naming_override",
                    "payload": {"series": "OTHER"},
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ],
        )


def test_personal_data_flag_compiles_from_field_row() -> None:
    """`personal_data: true` in the field row reaches the compiled field (#71)."""
    fields = [_field_row("email", personal_data=True), _field_row("phone")]
    document = _compile(fields=fields)
    by_name = {item.name: item for item in document.fields}
    assert by_name["email"].personal_data is True
    assert by_name["phone"].personal_data is False


def test_personal_data_flag_falls_back_to_raw_definition() -> None:
    """Scratch rows without the column still compile from the YAML definition."""
    entity = _entity_row(
        definition=json.dumps(
            {
                "entity": "Widget",
                "fields": [
                    {"name": "email", "type": "data", "personal_data": True},
                ],
            }
        )
    )
    fields = [{key: value for key, value in _field_row("email").items() if key != "personal_data"}]
    assert "personal_data" not in fields[0]
    document = compile_entity_document(
        entity=entity,
        fields=fields,
        entity_patches=[],
        customizations=[],
        views=[],
        version=7,
    )
    assert document.fields[0].personal_data is True


def test_server_default_flag_compiles_from_the_yaml_definition() -> None:
    """A server-owned default is metadata, not a web entity allowlist."""
    entity = _entity_row(
        definition=json.dumps(
            {
                "entity": "Widget",
                "fields": [
                    {"name": "currency_code", "type": "data", "server_default": True},
                    {"name": "customer_name", "type": "data"},
                ],
            }
        )
    )
    fields = [_field_row("currency_code"), _field_row("customer_name")]
    document = compile_entity_document(
        entity=entity,
        fields=fields,
        entity_patches=[],
        customizations=[],
        views=[],
        version=8,
    )
    by_name = {item.name: item for item in document.fields}
    assert by_name["currency_code"].server_default is True
    assert by_name["customer_name"].server_default is False


def test_personal_data_flag_flows_through_patches() -> None:
    """Module patches may add and modify the `personal_data` flag (#71)."""
    fields = [_field_row("email"), _field_row("phone")]
    patches = [
        {
            "module": "other",
            "payload": {
                "add_fields": [{"name": "mobile", "type": "data", "personal_data": True}],
                "modify_fields": [{"name": "email", "personal_data": True}],
            },
        }
    ]
    document = _compile(fields=fields, entity_patches=patches)
    by_name = {item.name: item for item in document.fields}
    assert by_name["mobile"].personal_data is True
    assert by_name["email"].personal_data is True
    assert by_name["phone"].personal_data is False


def test_personal_data_custom_field_reaches_compiled_document() -> None:
    """Tenant custom fields may be flagged personal; others reject the flag."""
    document = _compile(
        customizations=[
            {
                "id": "cust-personal",
                "target": "test.Widget",
                "kind": "custom_field",
                "payload": {"name": "nickname", "type": "data", "personal_data": True},
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ]
    )
    by_name = {item.name: item for item in document.fields}
    assert by_name["nickname"].personal_data is True
    with pytest.raises(MetadataCompileError, match="must be true or false"):
        _compile(
            customizations=[
                {
                    "id": "cust-bad",
                    "target": "test.Widget",
                    "kind": "custom_field",
                    "payload": {"name": "nick2", "type": "data", "personal_data": "yes"},
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ]
        )


def test_ledger_with_personal_data_is_a_layer_error() -> None:
    """A flagged ledger field can never be anonymized: compile fails (#71)."""
    entity = _entity_row(
        definition=json.dumps(
            {
                "entity": "Widget",
                "fields": [
                    {"name": "book", "type": "data"},
                    {"name": "amount", "type": "decimal", "personal_data": True},
                ],
                "ledger": {"dimensions": ["book"], "amounts": ["amount"]},
            }
        )
    )
    fields = [_field_row("book"), _field_row("amount", "decimal", personal_data=True)]
    with pytest.raises(MetadataCompileError, match="personal_data"):
        compile_entity_document(
            entity=entity,
            fields=fields,
            entity_patches=[],
            customizations=[],
            views=[],
            version=7,
        )
