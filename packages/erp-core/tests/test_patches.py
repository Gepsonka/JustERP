"""Tests for the metadata patch engine: entity patches and view patches.

Every patch fixture is validated against ``schemas/patch.schema.json``
before it reaches the engine, so the schema and the engine are tested
together. Operation lists passed without the ``target`` envelope exercise
the tenant ``view_patch`` customization shape (§8), which the same engine
serves.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from erp_core.metadata.patches import (
    PatchError,
    apply_entity_patch,
    apply_view_patch,
)
from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError as SchemaValidationError

SCHEMA_PATH = Path(__file__).resolve().parents[3] / "schemas" / "patch.schema.json"
SCHEMA: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
_VALIDATOR = Draft7Validator(SCHEMA)


def check_entity_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate an entity patch file against the schema, then hand it over."""
    _VALIDATOR.validate(patch)
    return patch


def check_view_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate a view patch file against the schema, then hand it over."""
    _VALIDATOR.validate(patch)
    return patch


def check_operations(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate a bare operations list (tenant customization shape)."""
    _VALIDATOR.validate({"target": "test.Widget.form", "operations": operations})
    return operations


def make_customer_entity() -> dict[str, Any]:
    """Fresh base entity; builders return new dicts so tests cannot leak state."""
    return {
        "entity": "Customer",
        "module": "test",
        "table": "test.widget",
        "label": "Customer",
        "fields": [
            {"name": "customer_name", "type": "text", "required": True, "in_list_view": True},
            {"name": "email", "type": "text"},
            {"name": "country", "type": "text", "in_list_view": True},
            {
                "name": "status",
                "type": "select",
                "options": {"choices": ["Active", "Inactive", "Blocked"]},
                "read_only": True,
            },
        ],
    }


def make_customer_form_view() -> dict[str, Any]:
    """Fresh base view mirroring ARCHITECTURE.md §7.4 plus §10.2 targets."""
    return {
        "view": "Customer.form",
        "entity": "test.Widget",
        "type": "form",
        "layout": [
            {
                "tab": {"id": "tab_details", "label": "Details"},
                "children": [
                    {
                        "section": {"id": "sec_header", "columns": 2},
                        "children": [
                            {"field": {"id": "f_email", "field": "email"}},
                            {"field": {"id": "f_country", "field": "country"}},
                        ],
                    },
                    {
                        "section": {"id": "sec_contact", "label": "Contact"},
                        "children": [
                            {"field": {"id": "f_phone", "field": "phone"}},
                            {"field": {"id": "f_fax", "field": "fax"}},
                        ],
                    },
                ],
            },
            {
                "tab": {"id": "tab_more", "label": "More Info"},
                "children": [
                    {"field": {"id": "f_status", "field": "status"}},
                ],
            },
        ],
    }


def ordered_ids(view: dict[str, Any]) -> list[str]:
    """Layout ids in document order (both children shapes from §7.4/§10.2)."""

    def walk(nodes: list[Any]) -> Any:
        for node in nodes:
            assert isinstance(node, dict)
            yield node
            children = node.get("children")
            if isinstance(children, list):
                yield from walk(children)
            for value in node.values():
                if isinstance(value, dict):
                    nested = value.get("children")
                    if isinstance(nested, list):
                        yield from walk(nested)

    ids: list[str] = []
    for element in walk(view["layout"]):
        direct = element.get("id")
        if isinstance(direct, str):
            ids.append(direct)
            continue
        for value in element.values():
            if isinstance(value, dict) and isinstance(value.get("id"), str):
                ids.append(value["id"])
                break
    return ids


def walk_elements(view: dict[str, Any]) -> Any:
    """Yield every layout element node (both children shapes from §7.4/§10.2)."""
    from collections.abc import Iterator

    def walk(nodes: list[Any]) -> Iterator[dict[str, Any]]:
        for node in nodes:
            assert isinstance(node, dict)
            yield node
            children = node.get("children")
            if isinstance(children, list):
                yield from walk(children)
            for value in node.values():
                if isinstance(value, dict):
                    nested = value.get("children")
                    if isinstance(nested, list):
                        yield from walk(nested)

    layout = view["layout"]
    assert isinstance(layout, list)
    yield from walk(layout)


def element_matches(node: dict[str, Any], ref: str) -> bool:
    """Whether layout element ``node`` carries the stable id ``ref``."""
    if node.get("id") == ref:
        return True
    return any(isinstance(value, dict) and value.get("id") == ref for value in node.values())


def find_node(view: dict[str, Any], ref: str) -> dict[str, Any]:
    """Locate the properties mapping carrying ``ref`` (for prop assertions)."""
    for element in walk_elements(view):
        assert isinstance(element, dict)
        if element.get("id") == ref:
            return element
        for value in element.values():
            if isinstance(value, dict) and value.get("id") == ref:
                return value
    raise AssertionError(f"test fixture has no element {ref!r}")


def find_element(view: dict[str, Any], ref: str) -> dict[str, Any]:
    """Locate the layout element node carrying ``ref`` (for children)."""
    for element in walk_elements(view):
        assert isinstance(element, dict)
        if element_matches(element, ref):
            return element
    raise AssertionError(f"test fixture has no element {ref!r}")


def child_ids(view: dict[str, Any], ref: str) -> list[str]:
    """Ids of the direct children of container ``ref``."""
    children = find_element(view, ref).get("children")
    assert isinstance(children, list)
    ids: list[str] = []
    for child in children:
        assert isinstance(child, dict)
        direct = child.get("id")
        if isinstance(direct, str):
            ids.append(direct)
        for value in child.values():
            if isinstance(value, dict) and isinstance(value.get("id"), str):
                ids.append(value["id"])
    return ids


def field_by_name(entity: dict[str, Any], name: str) -> dict[str, Any]:
    for field in entity["fields"]:
        assert isinstance(field, dict)
        if field.get("name") == name:
            return field
    raise AssertionError(f"test fixture has no field {name!r}")


# ---------------------------------------------------------------------------
# Acceptance: the loyalty patches from ARCHITECTURE.md §10.1 and §10.2
# ---------------------------------------------------------------------------


def test_an_added_uuid_column_holds_an_id() -> None:
    """Filters and the web form then treat it like the owner's own id fields (issue #501)."""
    fields = [
        {"name": "source", "type": "data", "column": {"type": "uuid"}},
        {"name": "note", "type": "data"},
    ]
    patch = check_entity_patch({"target": "test.Widget", "add_fields": fields})
    patched = apply_entity_patch(make_customer_entity(), patch, source="module:other")
    added = {field["name"]: field.get("holds_id", False) for field in patched["fields"][-2:]}
    assert added == {"source": True, "note": False}


def test_arch_loyalty_entity_patch() -> None:
    """Acceptance: §10.1 adds a column field and tightens email to required."""
    patch = check_entity_patch(
        {
            "target": "test.Widget",
            "add_fields": [
                {
                    "name": "loyalty_tier",
                    "type": "select",
                    "options": {"choices": ["Bronze", "Silver", "Gold"]},
                    "default": "Bronze",
                    "in_list_view": True,
                }
            ],
            "modify_fields": [{"name": "email", "required": True}],
        }
    )
    compiled = apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")

    added = field_by_name(compiled, "loyalty_tier")
    assert added["type"] == "select"
    assert added["options"] == {"choices": ["Bronze", "Silver", "Gold"]}
    assert field_by_name(compiled, "email")["required"] is True
    assert len(compiled["fields"]) == 5


def test_arch_loyalty_view_patch() -> None:
    """Acceptance: §10.2 inserts a field, a loyalty section, collapses and hides."""
    patch = check_view_patch(
        {
            "target": "test.Widget.form",
            "operations": [
                {
                    "op": "insert_after",
                    "ref": "f_email",
                    "element": {"field": {"id": "f_loyalty_tier", "field": "loyalty_tier"}},
                },
                {
                    "op": "insert_into",
                    "ref": "tab_details",
                    "position": "end",
                    "element": {
                        "section": {
                            "id": "sec_loyalty",
                            "label": "Loyalty",
                            "children": [
                                {"field": {"id": "f_loyalty_points", "field": "loyalty_points"}}
                            ],
                        }
                    },
                },
                {"op": "set_props", "ref": "sec_contact", "props": {"collapsible": True}},
                {"op": "hide", "ref": "f_fax"},
            ],
        }
    )
    compiled = apply_view_patch(
        make_customer_form_view(), patch, source="loyalty:customer_form.yaml"
    )

    ids = ordered_ids(compiled)
    assert ids.index("f_loyalty_tier") == ids.index("f_email") + 1
    assert "f_loyalty_points" in ids
    assert find_node(compiled, "sec_contact")["collapsible"] is True
    assert find_node(compiled, "f_fax")["hidden"] is True


# ---------------------------------------------------------------------------
# Entity patches: add_fields
# ---------------------------------------------------------------------------


def test_add_field_appends_and_leaves_base_untouched() -> None:
    entity = make_customer_entity()
    snapshot = copy.deepcopy(entity)
    patch = check_entity_patch(
        {
            "target": "test.Widget",
            "add_fields": [{"name": "loyalty_tier", "type": "text", "label": "Loyalty tier"}],
        }
    )

    compiled = apply_entity_patch(entity, patch, source="loyalty:customer.yaml")

    assert entity == snapshot
    assert compiled is not entity
    assert compiled["fields"] is not entity["fields"]
    assert [item["name"] for item in compiled["fields"]][-1] == "loyalty_tier"
    # Deep copy: mutating the result must not leak into the base.
    field_by_name(compiled, "email")["label"] = "changed"
    assert entity == snapshot


def test_add_field_rejects_duplicate_of_base_field() -> None:
    patch = check_entity_patch(
        {"target": "test.Widget", "add_fields": [{"name": "email", "type": "text"}]}
    )
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")
    assert exc_info.value.source == "loyalty:customer.yaml"
    assert exc_info.value.op_index == 0
    assert exc_info.value.ref == "email"


def test_add_field_rejects_duplicate_within_one_patch() -> None:
    patch = check_entity_patch(
        {
            "target": "test.Widget",
            "add_fields": [
                {"name": "loyalty_tier", "type": "text"},
                {"name": "loyalty_tier", "type": "text"},
            ],
        }
    )
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")
    assert exc_info.value.op_index == 1
    assert exc_info.value.ref == "loyalty_tier"


def test_add_field_rejects_missing_name_and_unknown_type() -> None:
    # Bypasses schema validation on purpose: the schema already rejects this
    # (see test_schema_rejects_malformed_patches); here the engine's own
    # defense-in-depth is under test.
    no_name = {"target": "test.Widget", "add_fields": [{"type": "text"}]}
    with pytest.raises(PatchError):
        apply_entity_patch(make_customer_entity(), no_name, source="loyalty:customer.yaml")

    bad_type = {"target": "test.Widget", "add_fields": [{"name": "x", "type": "txet"}]}
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), bad_type, source="loyalty:customer.yaml")
    assert exc_info.value.ref == "x"


def test_add_field_rejects_unknown_patch_keys() -> None:
    patch = {"target": "test.Widget", "add_field": [{"name": "x", "type": "text"}]}
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")
    assert "add_field" in str(exc_info.value)


def test_empty_entity_patch_is_rejected() -> None:
    with pytest.raises(PatchError):
        apply_entity_patch(
            make_customer_entity(), {"target": "test.Widget"}, source="loyalty:customer.yaml"
        )


# ---------------------------------------------------------------------------
# Entity patches: modify_fields (tightening only, §8)
# ---------------------------------------------------------------------------


def test_modify_may_require_optional_field() -> None:
    patch = check_entity_patch(
        {"target": "test.Widget", "modify_fields": [{"name": "email", "required": True}]}
    )
    compiled = apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")
    assert field_by_name(compiled, "email")["required"] is True


def test_modify_may_not_make_required_field_optional() -> None:
    patch = check_entity_patch(
        {"target": "test.Widget", "modify_fields": [{"name": "customer_name", "required": False}]}
    )
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")
    assert exc_info.value.source == "loyalty:customer.yaml"
    assert exc_info.value.op_index == 0
    assert exc_info.value.ref == "customer_name"


def test_modify_may_change_labels_and_list_flags_both_ways() -> None:
    patch = check_entity_patch(
        {
            "target": "test.Widget",
            "modify_fields": [
                {
                    "name": "country",
                    "label": "Country of residence",
                    "in_list_view": False,
                    "in_filter": True,
                }
            ],
        }
    )
    compiled = apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")
    modified = field_by_name(compiled, "country")
    assert modified["label"] == "Country of residence"
    assert modified["in_list_view"] is False
    assert modified["in_filter"] is True


def test_modify_may_set_read_only_but_never_unset_it() -> None:
    patch = check_entity_patch(
        {"target": "test.Widget", "modify_fields": [{"name": "email", "read_only": True}]}
    )
    compiled = apply_entity_patch(make_customer_entity(), patch, source="loyalty:customer.yaml")
    assert field_by_name(compiled, "email")["read_only"] is True

    loosening = check_entity_patch(
        {"target": "test.Widget", "modify_fields": [{"name": "status", "read_only": False}]}
    )
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), loosening, source="loyalty:customer.yaml")
    assert exc_info.value.ref == "status"


def test_modify_may_narrow_select_choices_but_never_widen_them() -> None:
    narrowing = check_entity_patch(
        {
            "target": "test.Widget",
            "modify_fields": [{"name": "status", "options": {"choices": ["Active", "Inactive"]}}],
        }
    )
    compiled = apply_entity_patch(make_customer_entity(), narrowing, source="t:patch.yaml")
    assert field_by_name(compiled, "status")["options"] == {"choices": ["Active", "Inactive"]}

    widening = check_entity_patch(
        {
            "target": "test.Widget",
            "modify_fields": [{"name": "status", "options": {"choices": ["Active", "Prospect"]}}],
        }
    )
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), widening, source="t:patch.yaml")
    assert exc_info.value.ref == "status"


def test_modify_may_not_narrow_choices_the_base_field_lacks() -> None:
    patch = check_entity_patch(
        {
            "target": "test.Widget",
            "modify_fields": [{"name": "country", "options": {"choices": ["HU"]}}],
        }
    )
    with pytest.raises(PatchError):
        apply_entity_patch(make_customer_entity(), patch, source="t:patch.yaml")


def test_modify_may_not_change_type_or_target() -> None:
    for key, value in (("type", "int"), ("target", "test.Other")):
        entity = make_customer_entity()
        field_by_name(entity, "email")["type"] = "text"
        patch = {"target": "test.Widget", "modify_fields": [{"name": "email", key: value}]}
        with pytest.raises(PatchError) as exc_info:
            apply_entity_patch(entity, patch, source="t:patch.yaml")
        assert exc_info.value.ref == "email"


def test_modify_accepts_type_and_target_restated_unchanged() -> None:
    entity = make_customer_entity()
    field_by_name(entity, "email")["type"] = "text"
    patch = check_entity_patch(
        {
            "target": "test.Widget",
            "modify_fields": [{"name": "email", "type": "text", "label": "E-mail"}],
        }
    )
    compiled = apply_entity_patch(entity, patch, source="t:patch.yaml")
    assert field_by_name(compiled, "email")["label"] == "E-mail"


def test_modify_rejects_unknown_field_and_unknown_keys() -> None:
    unknown_field = check_entity_patch(
        {"target": "test.Widget", "modify_fields": [{"name": "nope", "required": True}]}
    )
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(make_customer_entity(), unknown_field, source="t:patch.yaml")
    assert exc_info.value.ref == "nope"

    unknown_key = {
        "target": "test.Widget",
        "modify_fields": [{"name": "email", "default": "x@y.z"}],
    }
    with pytest.raises(PatchError):
        apply_entity_patch(make_customer_entity(), unknown_key, source="t:patch.yaml")


def test_modify_rejects_non_boolean_flags() -> None:
    patch = {
        "target": "test.Widget",
        "modify_fields": [{"name": "email", "required": "yes"}],
    }
    with pytest.raises(PatchError):
        apply_entity_patch(make_customer_entity(), patch, source="t:patch.yaml")


def test_modify_field_added_by_earlier_patch_in_sequence() -> None:
    """Module B tightens a field module A added: patches apply in order."""
    step_a = apply_entity_patch(
        make_customer_entity(),
        check_entity_patch(
            {
                "target": "test.Widget",
                "add_fields": [{"name": "loyalty_tier", "type": "text"}],
            }
        ),
        source="module_a:customer.yaml",
    )
    compiled = apply_entity_patch(
        step_a,
        check_entity_patch(
            {
                "target": "test.Widget",
                "modify_fields": [{"name": "loyalty_tier", "required": True}],
            }
        ),
        source="module_b:customer.yaml",
    )
    assert field_by_name(compiled, "loyalty_tier")["required"] is True


def test_entity_error_in_second_patch_names_second_source() -> None:
    step_a = apply_entity_patch(
        make_customer_entity(),
        check_entity_patch(
            {
                "target": "test.Widget",
                "add_fields": [{"name": "x", "type": "text", "required": True}],
            }
        ),
        source="module_a:customer.yaml",
    )
    with pytest.raises(PatchError) as exc_info:
        apply_entity_patch(
            step_a,
            check_entity_patch(
                {"target": "test.Widget", "modify_fields": [{"name": "x", "required": False}]}
            ),
            source="module_b:customer.yaml",
        )
    assert exc_info.value.source == "module_b:customer.yaml"
    assert "module_a" not in str(exc_info.value)


# ---------------------------------------------------------------------------
# View patches: insert_before / insert_after
# ---------------------------------------------------------------------------


def test_insert_before_and_after_place_siblings() -> None:
    view = make_customer_form_view()
    snapshot = copy.deepcopy(view)
    operations = check_operations(
        [
            {
                "op": "insert_before",
                "ref": "f_country",
                "element": {"field": {"id": "f_region", "field": "region"}},
            },
            {
                "op": "insert_after",
                "ref": "f_email",
                "element": {"field": {"id": "f_loyalty_tier", "field": "loyalty_tier"}},
            },
        ]
    )
    compiled = apply_view_patch(view, operations, source="loyalty:customer_form.yaml")

    assert view == snapshot
    ids = ordered_ids(compiled)
    assert ids.index("f_region") == ids.index("f_country") - 1
    assert ids.index("f_loyalty_tier") == ids.index("f_email") + 1


def test_insert_before_top_level_item() -> None:
    operations = check_operations(
        [
            {
                "op": "insert_before",
                "ref": "tab_more",
                "element": {"tab": {"id": "tab_extra", "label": "Extra"}},
            }
        ]
    )
    compiled = apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    assert ordered_ids(compiled).index("tab_extra") == ordered_ids(compiled).index("tab_more") - 1


def test_insert_into_start_end_and_index() -> None:
    base_operations = [
        {
            "op": "insert_into",
            "ref": "sec_contact",
            "position": "start",
            "element": {"field": {"id": "f_first", "field": "first"}},
        }
    ]
    view = apply_view_patch(
        make_customer_form_view(),
        check_operations(base_operations),
        source="t:patch.yaml",
    )
    assert child_ids(view, "sec_contact")[0] == "f_first"

    end_view = apply_view_patch(
        make_customer_form_view(),
        check_operations(
            [
                {
                    "op": "insert_into",
                    "ref": "sec_contact",
                    "element": {"field": {"id": "f_last", "field": "last"}},
                }
            ]
        ),
        source="t:patch.yaml",
    )
    assert child_ids(end_view, "sec_contact")[-1] == "f_last"

    indexed_view = apply_view_patch(
        make_customer_form_view(),
        check_operations(
            [
                {
                    "op": "insert_into",
                    "ref": "sec_contact",
                    "position": 1,
                    "element": {"field": {"id": "f_mid", "field": "mid"}},
                }
            ]
        ),
        source="t:patch.yaml",
    )
    assert child_ids(indexed_view, "sec_contact")[1] == "f_mid"


def test_insert_into_rejects_bad_position_and_leaf_field() -> None:
    for position in ("middle", -1, 99):
        operations = [
            {
                "op": "insert_into",
                "ref": "sec_contact",
                "position": position,
                "element": {"field": {"id": "f_x", "field": "x"}},
            }
        ]
        with pytest.raises(PatchError) as exc_info:
            apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
        assert exc_info.value.ref == "sec_contact"

    into_leaf = [
        {
            "op": "insert_into",
            "ref": "f_email",
            "position": "end",
            "element": {"field": {"id": "f_x", "field": "x"}},
        }
    ]
    with pytest.raises(PatchError):
        apply_view_patch(make_customer_form_view(), into_leaf, source="t:patch.yaml")


def test_insert_into_supports_props_level_children_shape() -> None:
    """The §10.2 patch shape nests children inside the kind properties."""
    view = {
        "view": "X.form",
        "layout": [
            {"tab": {"id": "tab_main", "label": "Main", "children": []}},
        ],
    }
    operations = check_operations(
        [
            {
                "op": "insert_into",
                "ref": "tab_main",
                "position": "end",
                "element": {"field": {"id": "f_a", "field": "a"}},
            }
        ]
    )
    compiled = apply_view_patch(view, operations, source="t:patch.yaml")
    assert ordered_ids(compiled) == ["tab_main", "f_a"]


# ---------------------------------------------------------------------------
# View patches: move
# ---------------------------------------------------------------------------


def test_move_next_to_sibling_and_into_container() -> None:
    operations = check_operations(
        [{"op": "move", "ref": "f_fax", "target": "f_email", "position": "before"}]
    )
    compiled = apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    ids = ordered_ids(compiled)
    assert ids.index("f_fax") == ids.index("f_email") - 1
    assert "f_fax" not in child_ids(compiled, "sec_contact")

    into_operations = check_operations(
        [{"op": "move", "ref": "f_status", "target": "sec_header", "position": "start"}]
    )
    moved = apply_view_patch(make_customer_form_view(), into_operations, source="t:patch.yaml")
    assert child_ids(moved, "sec_header")[0] == "f_status"


def test_move_rejects_self_move_and_move_into_own_descendant() -> None:
    self_move = [{"op": "move", "ref": "f_email", "target": "f_email", "position": "before"}]
    with pytest.raises(PatchError):
        apply_view_patch(make_customer_form_view(), self_move, source="t:patch.yaml")

    into_descendant = [
        {"op": "move", "ref": "tab_details", "target": "f_email", "position": "before"}
    ]
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(make_customer_form_view(), into_descendant, source="t:patch.yaml")
    assert exc_info.value.ref == "tab_details"


# ---------------------------------------------------------------------------
# View patches: replace / hide / remove / set_props
# ---------------------------------------------------------------------------


def test_replace_swaps_element() -> None:
    operations = check_operations(
        [
            {
                "op": "replace",
                "ref": "f_fax",
                "element": {"field": {"id": "f_mobile", "field": "mobile"}},
            }
        ]
    )
    compiled = apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    ids = ordered_ids(compiled)
    assert "f_fax" not in ids
    assert "f_mobile" in ids


def test_replace_rejects_id_collision() -> None:
    operations = [
        {
            "op": "replace",
            "ref": "f_fax",
            "element": {"field": {"id": "f_email", "field": "mobile"}},
        }
    ]
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    assert "duplicate" in str(exc_info.value)


def test_hide_marks_hidden_and_is_idempotent() -> None:
    operations = check_operations([{"op": "hide", "ref": "f_fax"}])
    once = apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    assert find_node(once, "f_fax")["hidden"] is True

    twice = apply_view_patch(
        once, check_operations([{"op": "hide", "ref": "f_fax"}]), source="t:second.yaml"
    )
    assert find_node(twice, "f_fax")["hidden"] is True
    # Hiding keeps the element resolvable (unlike remove).
    assert "f_fax" in ordered_ids(twice)


def test_remove_deletes_subtree() -> None:
    operations = check_operations([{"op": "remove", "ref": "sec_contact"}])
    compiled = apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    ids = ordered_ids(compiled)
    assert "sec_contact" not in ids
    assert "f_phone" not in ids
    assert "f_fax" not in ids


def test_op_on_removed_element_names_source_op_and_ref() -> None:
    operations = [
        {"op": "remove", "ref": "sec_contact"},
        {"op": "hide", "ref": "f_phone"},
    ]
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(make_customer_form_view(), operations, source="loyalty:patch.yaml")
    assert exc_info.value.source == "loyalty:patch.yaml"
    assert exc_info.value.op_index == 1
    assert exc_info.value.ref == "f_phone"
    assert "removed" in str(exc_info.value)


def test_set_props_merges_without_touching_id() -> None:
    operations = check_operations(
        [
            {
                "op": "set_props",
                "ref": "sec_contact",
                "props": {"collapsible": True, "label": "Contact info"},
            }
        ]
    )
    compiled = apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    section = find_node(compiled, "sec_contact")
    assert section["collapsible"] is True
    assert section["label"] == "Contact info"
    assert section["id"] == "sec_contact"


def test_set_props_rejects_id_change() -> None:
    operations = [{"op": "set_props", "ref": "sec_contact", "props": {"id": "sec_other"}}]
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    assert exc_info.value.ref == "sec_contact"


# ---------------------------------------------------------------------------
# View patch errors: unknown refs, duplicates, malformed ops
# ---------------------------------------------------------------------------


def _op_with_missing_ref(op_name: str) -> dict[str, Any]:
    base: dict[str, Any] = {"op": op_name, "ref": "f_nope"}
    if op_name in ("insert_before", "insert_after", "replace"):
        base["element"] = {"field": {"id": "f_new", "field": "new"}}
    elif op_name == "insert_into":
        base["position"] = "end"
        base["element"] = {"field": {"id": "f_new", "field": "new"}}
    elif op_name == "move":
        base["target"] = "f_email"
        base["position"] = "before"
    elif op_name == "set_props":
        base["props"] = {"collapsible": True}
    return base


def test_missing_ref_fails_for_every_op() -> None:
    """Acceptance: a missing ref fails the patch with source, op index and ref."""
    op_names = [
        "insert_before",
        "insert_after",
        "insert_into",
        "move",
        "replace",
        "hide",
        "remove",
        "set_props",
    ]
    for op_name in op_names:
        with pytest.raises(PatchError) as exc_info:
            apply_view_patch(
                make_customer_form_view(),
                [_op_with_missing_ref(op_name)],
                source="loyalty:customer_form.yaml",
            )
        assert exc_info.value.source == "loyalty:customer_form.yaml"
        assert exc_info.value.op_index == 0
        assert exc_info.value.ref == "f_nope"
        assert "loyalty:customer_form.yaml" in str(exc_info.value)


def test_duplicate_id_after_insert_is_rejected() -> None:
    operations = [
        {
            "op": "insert_after",
            "ref": "f_email",
            "element": {"field": {"id": "f_country", "field": "other"}},
        }
    ]
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    assert "duplicate" in str(exc_info.value)


def test_base_view_with_duplicate_ids_is_rejected() -> None:
    view = make_customer_form_view()
    header_children = find_element(view, "sec_header").get("children")
    assert isinstance(header_children, list)
    header_children.append({"field": {"id": "f_email", "field": "copy"}})
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(
            view,
            check_operations([{"op": "hide", "ref": "f_fax"}]),
            source="t:patch.yaml",
        )
    assert exc_info.value.ref == "f_email"


def test_unknown_op_and_unknown_keys_are_rejected() -> None:
    unknown_op = [{"op": "teleport", "ref": "f_email"}]
    with pytest.raises(PatchError):
        apply_view_patch(make_customer_form_view(), unknown_op, source="t:patch.yaml")

    typo_key = [
        {
            "op": "insert_after",
            "ref": "f_email",
            "elemnet": {"field": {"id": "f_x", "field": "x"}},
        }
    ]
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(make_customer_form_view(), typo_key, source="t:patch.yaml")
    assert "elemnet" in str(exc_info.value)


def test_inserted_element_needs_stable_id() -> None:
    operations = [{"op": "insert_after", "ref": "f_email", "element": {"field": {"field": "x"}}}]
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(make_customer_form_view(), operations, source="t:patch.yaml")
    assert exc_info.value.op_index == 0


def test_view_patch_does_not_mutate_inputs() -> None:
    view = make_customer_form_view()
    view_snapshot = copy.deepcopy(view)
    operations = check_operations(
        [
            {
                "op": "insert_after",
                "ref": "f_email",
                "element": {"field": {"id": "f_new", "field": "new"}},
            },
            {"op": "set_props", "ref": "sec_contact", "props": {"collapsible": True}},
        ]
    )
    operations_snapshot = copy.deepcopy(operations)

    apply_view_patch(view, operations, source="t:patch.yaml")

    assert view == view_snapshot
    assert operations == operations_snapshot


def test_tenant_operations_list_shape_uses_same_engine() -> None:
    """Bare operation lists (tenant view_patch payloads) apply identically."""
    operations = check_operations([{"op": "hide", "ref": "f_fax"}])
    compiled = apply_view_patch(make_customer_form_view(), operations, source="tenant:acme")
    assert find_node(compiled, "f_fax")["hidden"] is True


# ---------------------------------------------------------------------------
# Ordering: module B targets an element module A inserted
# ---------------------------------------------------------------------------


def test_sequential_patches_where_b_targets_an_element_a_inserted() -> None:
    patch_a = check_view_patch(
        {
            "target": "test.Widget.form",
            "operations": [
                {
                    "op": "insert_into",
                    "ref": "tab_details",
                    "position": "end",
                    "element": {
                        "section": {
                            "id": "sec_loyalty",
                            "label": "Loyalty",
                            "children": [
                                {"field": {"id": "f_loyalty_tier", "field": "loyalty_tier"}}
                            ],
                        }
                    },
                }
            ],
        }
    )
    step_a = apply_view_patch(make_customer_form_view(), patch_a, source="module_a:form.yaml")

    patch_b = check_view_patch(
        {
            "target": "test.Widget.form",
            "operations": [
                {
                    "op": "insert_after",
                    "ref": "f_loyalty_tier",
                    "element": {"field": {"id": "f_loyalty_points", "field": "points"}},
                }
            ],
        }
    )
    compiled = apply_view_patch(step_a, patch_b, source="module_b:form.yaml")

    ids = ordered_ids(compiled)
    assert ids.index("f_loyalty_points") == ids.index("f_loyalty_tier") + 1


def test_error_in_second_patch_names_second_source() -> None:
    step_a = apply_view_patch(
        make_customer_form_view(),
        check_view_patch(
            {
                "target": "test.Widget.form",
                "operations": [{"op": "hide", "ref": "f_fax"}],
            }
        ),
        source="module_a:form.yaml",
    )
    with pytest.raises(PatchError) as exc_info:
        apply_view_patch(
            step_a,
            [{"op": "hide", "ref": "f_missing"}],
            source="module_b:form.yaml",
        )
    assert exc_info.value.source == "module_b:form.yaml"
    assert exc_info.value.op_index == 0
    assert exc_info.value.ref == "f_missing"


# ---------------------------------------------------------------------------
# Schema: patch.schema.json validates good patches and rejects bad ones
# ---------------------------------------------------------------------------


def test_schema_accepts_arch_entity_and_view_patches() -> None:
    _VALIDATOR.validate(
        {
            "target": "test.Widget",
            "add_fields": [{"name": "loyalty_tier", "type": "select"}],
            "modify_fields": [{"name": "email", "required": True}],
        }
    )
    _VALIDATOR.validate(
        {
            "target": "test.Widget.form",
            "operations": [
                {
                    "op": "insert_after",
                    "ref": "f_email",
                    "element": {"field": {"id": "f_x", "field": "x"}},
                },
                {"op": "move", "ref": "f_x", "target": "f_email", "position": "before"},
            ],
        }
    )


def test_schema_rejects_malformed_patches() -> None:
    bad_patches = [
        # Unknown op.
        {
            "target": "test.Widget.form",
            "operations": [{"op": "teleport", "ref": "f_email"}],
        },
        # Missing ref.
        {
            "target": "test.Widget.form",
            "operations": [{"op": "hide"}],
        },
        # Position of the wrong type.
        {
            "target": "test.Widget.form",
            "operations": [{"op": "insert_into", "ref": "tab_details", "position": "middle"}],
        },
        # Move position valid only for siblings is rejected on insert_into.
        {
            "target": "test.Widget.form",
            "operations": [
                {
                    "op": "insert_into",
                    "ref": "tab_details",
                    "position": "before",
                    "element": {"field": {"id": "f_x", "field": "x"}},
                }
            ],
        },
        # Entity patch with neither add_fields nor modify_fields.
        {"target": "test.Widget"},
        # modify_fields with an unsupported key.
        {
            "target": "test.Widget",
            "modify_fields": [{"name": "email", "default": "x@y.z"}],
        },
        # Unknown field type.
        {
            "target": "test.Widget",
            "add_fields": [{"name": "x", "type": "txet"}],
        },
    ]
    for bad_patch in bad_patches:
        with pytest.raises(SchemaValidationError):
            _VALIDATOR.validate(bad_patch)
