"""Declarative metadata patch engine for entity patches and view patches.

One engine serves module patches (``ARCHITECTURE.md`` §10.1, §10.2) and
tenant ``view_patch`` customizations (§8): both are operation lists applied
to plain ``dict`` structures loaded from YAML. The engine is pure -- no
database, no I/O -- and never mutates its inputs: every apply function
deep-copies the base structure and returns a new one.

Entity patches (``ARCHITECTURE.md`` §10.1)::

    patch = {
        "target": "crm.Customer",
        "add_fields": [
            {"name": "loyalty_tier", "type": "select",
             "options": {"choices": ["Bronze", "Silver", "Gold"]}},
        ],
        "modify_fields": [
            {"name": "email", "required": True},
        ],
    }
    compiled = apply_entity_patch(entity, patch, source="loyalty:customer.yaml")

``modify_fields`` may only *tighten* (§8, tighten-only table in
``erp_core.metadata.customizations``): a patch may set ``required``/``read_only``/
``unique`` to ``True``, raise ``permlevel``, lower ``max_length``, narrow a
select's ``choices``, and change labels and list/filter flags. Making a required
field optional, widening choices, raising ``max_length``, lowering ``permlevel``,
or changing ``type``/``target``/``storage`` raises :class:`PatchError`.

View patches (``ARCHITECTURE.md`` §10.2)::

    patch = {
        "target": "crm.Customer.form",
        "operations": [
            {"op": "insert_after", "ref": "f_email",
             "element": {"field": {"id": "f_loyalty_tier", "field": "loyalty_tier"}}},
            {"op": "hide", "ref": "f_fax"},
        ],
    }
    compiled = apply_view_patch(view, patch, source="loyalty:customer_form.yaml")

Tenant ``view_patch`` customizations use the same operation format, so the
operations may also be passed directly as a list (without the ``target``
envelope)::

    apply_view_patch(view, [{"op": "hide", "ref": "f_fax"}], source="tenant:acme")

Supported view ops:

- ``insert_before`` / ``insert_after``: insert ``element`` as a sibling of
  ``ref`` (``ref`` may be a top-level layout item).
- ``insert_into``: insert ``element`` as a child of the ``ref`` container.
  ``position`` is ``"start"``, ``"end"`` (the default) or a 0-based index.
- ``move``: move ``ref`` next to ``target`` (``position`` ``"before"`` /
  ``"after"``) or into ``target`` (``position`` ``"start"`` / ``"end"`` /
  index, default ``"end"``).
- ``replace``: swap ``ref`` for ``element``.
- ``hide``: mark ``ref`` with ``hidden: True`` (reversible, unlike removal).
- ``remove``: delete ``ref`` and its subtree.
- ``set_props``: shallow-merge ``props`` into ``ref``'s properties. The
  element ``id`` cannot be changed this way (use ``replace``).

Layout elements are resolved by their stable ``id`` anywhere in the tree
(``ARCHITECTURE.md`` §7.4): the ``id`` may sit on the element itself or
inside its kind properties (``{"field": {"id": ...}}``), and ``children``
may sit next to the kind key or inside the kind properties -- both shapes
from the architecture document are understood. A missing ``ref``, a
duplicate id after a patch, or an op on an element removed earlier in the
same patch raises :class:`PatchError` naming the patch ``source``, the op
index and the ``ref``.

Sequential patches (module A, then module B) are applied with sequential
calls, each with its own ``source`` so errors always blame the right patch::

    step_a = apply_view_patch(view, patch_a, source="module_a:form.yaml")
    compiled = apply_view_patch(step_a, patch_b, source="module_b:form.yaml")

``meta.patch`` rows store exactly the patch mappings this engine consumes:
``{"target": ..., "add_fields": ..., "modify_fields": ...}`` or
``{"target": ..., "operations": [...]}`` (see ``schemas/patch.schema.json``).
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, Final

from erp_core.kernel.schema.field_types import holds_record_id

__all__ = [
    "FIELD_TYPES",
    "VIEW_OPS",
    "PatchError",
    "apply_entity_patch",
    "apply_view_patch",
]

#: Field types accepted by ``add_fields`` (``ARCHITECTURE.md`` §7.2).
FIELD_TYPES: Final[frozenset[str]] = frozenset(
    {
        "data",
        "text",
        "long_text",
        "rich_text",
        "int",
        "decimal",
        "currency",
        "percent",
        "quantity",
        "check",
        "date",
        "datetime",
        "time",
        "select",
        "multi_select",
        "link",
        "dynamic_link",
        "table",
        "attachment",
        "image",
        "json",
        "computed",
    }
)

#: View operations accepted by :func:`apply_view_patch` (§10.2).
VIEW_OPS: Final[tuple[str, ...]] = (
    "insert_before",
    "insert_after",
    "insert_into",
    "move",
    "replace",
    "hide",
    "remove",
    "set_props",
)

_FIELD_NAME: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Field types that hold files. A child entity cannot have them: a file belongs
#: to a document, and the rights to it come from there (issue #514).
FILE_FIELD_TYPES: Final = frozenset({"attachment", "image"})

_ENTITY_PATCH_KEYS: Final[frozenset[str]] = frozenset({"target", "add_fields", "modify_fields"})

#: Keys a ``modify_fields`` entry may touch. Direction is enforced per
#: property by the tighten-only table (``customizations.check_tightening``,
#: ARCHITECTURE.md §8): ``required``/``read_only``/``unique``/``permlevel``
#: may only tighten, ``type``/``target``/``storage`` may only be restated
#: unchanged, labels and list/filter flags are free. ``default`` stays
#: rejected here so module patches can never change runtime defaults —
#: tenants set their own via ``property_override`` (§8 layer 3).
_MODIFIABLE_FIELD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "name",
        "label",
        "required",
        "read_only",
        "unique",
        "permlevel",
        "options",
        "in_list_view",
        "in_filter",
        "ignore_user_permissions",
        "personal_data",
        "type",
        "target",
        "storage",
    }
)

_VIEW_PATCH_KEYS: Final[frozenset[str]] = frozenset({"target", "operations"})

_OP_KEYS: Final[dict[str, frozenset[str]]] = {
    "insert_before": frozenset({"op", "ref", "element"}),
    "insert_after": frozenset({"op", "ref", "element"}),
    "insert_into": frozenset({"op", "ref", "position", "element"}),
    "move": frozenset({"op", "ref", "target", "position"}),
    "replace": frozenset({"op", "ref", "element"}),
    "hide": frozenset({"op", "ref"}),
    "remove": frozenset({"op", "ref"}),
    "set_props": frozenset({"op", "ref", "props"}),
}


class PatchError(Exception):
    """A patch that cannot be applied.

    Raised for missing refs, duplicate ids, operations on removed elements,
    and tightening violations (§8). The message always names the patch
    ``source`` and, for view operations, the op index and ``ref``; the same
    values are available as attributes so callers (``erp metadata compile
    --check``) can render them programmatically.
    """

    def __init__(
        self,
        message: str,
        *,
        source: str,
        op_index: int | None = None,
        ref: str | None = None,
    ) -> None:
        super().__init__(message)
        self.source = source
        self.op_index = op_index
        self.ref = ref


def _fail(
    *,
    source: str,
    detail: str,
    op_index: int | None = None,
    ref: str | None = None,
) -> PatchError:
    """Build a :class:`PatchError` whose message names source, op and ref."""
    location = source
    if op_index is not None:
        location += f" op {op_index}"
    if ref is not None:
        location += f" ref '{ref}'"
    return PatchError(f"[{location}] {detail}", source=source, op_index=op_index, ref=ref)


def _require_source(source: str) -> None:
    if not isinstance(source, str) or not source:
        raise ValueError(
            "patch 'source' must be a non-empty string like "
            "'loyalty:customer_form.yaml' so errors blame the right patch"
        )


def _op_ref(op: Mapping[str, Any]) -> str | None:
    ref = op.get("ref")
    return ref if isinstance(ref, str) and ref else None


# ---------------------------------------------------------------------------
# Entity patches (§10.1, tightening rules in §8)
# ---------------------------------------------------------------------------


def apply_entity_patch(
    entity: Mapping[str, Any], patch: Mapping[str, Any], *, source: str
) -> dict[str, Any]:
    """Apply one entity patch (``add_fields``/``modify_fields``) to ``entity``.

    Both inputs are plain structures loaded from YAML. Neither is mutated:
    the return value is a deep copy of ``entity`` with the patch applied.
    ``source`` labels the patch file (``'loyalty:customer.yaml'``) and is
    included in every :class:`PatchError` this patch raises.
    """
    _require_source(source)
    if not isinstance(entity, Mapping):
        raise _fail(source=source, detail="entity must be a mapping loaded from entity YAML")
    if not isinstance(patch, Mapping):
        raise _fail(
            source=source,
            detail="entity patch must be a mapping with 'add_fields'/'modify_fields'",
        )
    unknown_keys = sorted(str(key) for key in patch if key not in _ENTITY_PATCH_KEYS)
    if unknown_keys:
        raise _fail(
            source=source,
            detail=f"unknown patch keys {unknown_keys}; "
            "expected only 'target', 'add_fields' and 'modify_fields'",
        )
    add_fields = patch.get("add_fields", [])
    modify_fields = patch.get("modify_fields", [])
    if not isinstance(add_fields, list):
        raise _fail(source=source, detail="'add_fields' must be a list of field mappings")
    if not isinstance(modify_fields, list):
        raise _fail(source=source, detail="'modify_fields' must be a list of field mappings")
    if not add_fields and not modify_fields:
        raise _fail(
            source=source,
            detail="patch defines no changes; add 'add_fields' and/or 'modify_fields'",
        )

    working: dict[str, Any] = copy.deepcopy(dict(entity))
    raw_fields = working.get("fields", [])
    if not isinstance(raw_fields, list):
        raise _fail(source=source, detail="entity 'fields' must be a list")
    fields: list[Any] = raw_fields
    working["fields"] = fields

    positions: dict[str, int] = {}
    for index, existing in enumerate(fields):
        if not isinstance(existing, Mapping):
            raise _fail(source=source, detail=f"entity fields[{index}] must be a mapping")
        existing_name = existing.get("name")
        if not isinstance(existing_name, str) or not existing_name:
            raise _fail(source=source, detail=f"entity fields[{index}] is missing a field name")
        if existing_name in positions:
            raise _fail(
                source=source,
                detail=f"base entity already defines field '{existing_name}' twice",
                ref=existing_name,
            )
        positions[existing_name] = index

    for op_index, item in enumerate(add_fields):
        _apply_add_field(fields, positions, item, source=source, op_index=op_index)
    for op_index, item in enumerate(modify_fields):
        _apply_field_modification(fields, positions, item, source=source, op_index=op_index)
    return working


def _check_flag(
    item: Mapping[str, Any],
    key: str,
    *,
    source: str,
    op_index: int,
    ref: str | None,
    where: str,
) -> None:
    if key in item and type(item[key]) is not bool:
        raise _fail(
            source=source,
            detail=f"{where} '{key}' must be true or false, got {item[key]!r}",
            op_index=op_index,
            ref=ref,
        )


def _apply_add_field(
    fields: list[Any],
    positions: dict[str, int],
    item: Any,
    *,
    source: str,
    op_index: int,
) -> None:
    where = f"add_fields[{op_index}]"
    if not isinstance(item, Mapping):
        raise _fail(source=source, detail=f"{where} must be a mapping", op_index=op_index)
    name = item.get("name")
    ref = name if isinstance(name, str) and name else None
    if not isinstance(name, str) or not name or _FIELD_NAME.match(name) is None:
        raise _fail(
            source=source,
            detail=f"{where} needs a valid field name (letters, digits, underscore)",
            op_index=op_index,
            ref=ref,
        )
    field_type = item.get("type")
    if not isinstance(field_type, str) or field_type not in FIELD_TYPES:
        raise _fail(
            source=source,
            detail=f"{where} field '{name}' has unknown type {field_type!r}; "
            f"expected one of {sorted(FIELD_TYPES)}",
            op_index=op_index,
            ref=name,
        )
    if name in positions:
        raise _fail(
            source=source,
            detail=f"{where} field '{name}' already exists on the entity",
            op_index=op_index,
            ref=name,
        )
    for flag in (
        "required",
        "read_only",
        "in_list_view",
        "in_filter",
        "ignore_user_permissions",
        "personal_data",
    ):
        _check_flag(item, flag, source=source, op_index=op_index, ref=name, where=where)
    if "label" in item and (not isinstance(item["label"], str) or not item["label"]):
        raise _fail(
            source=source,
            detail=f"{where} field '{name}' 'label' must be a non-empty string",
            op_index=op_index,
            ref=name,
        )
    if "options" in item and not isinstance(item["options"], Mapping):
        raise _fail(
            source=source,
            detail=f"{where} field '{name}' 'options' must be a mapping",
            op_index=op_index,
            ref=name,
        )
    positions[name] = len(fields)
    added = copy.deepcopy(dict(item))
    if holds_record_id(item):
        added["holds_id"] = True
    fields.append(added)


def _apply_field_modification(
    fields: list[Any],
    positions: Mapping[str, int],
    item: Any,
    *,
    source: str,
    op_index: int,
) -> None:
    where = f"modify_fields[{op_index}]"
    if not isinstance(item, Mapping):
        raise _fail(source=source, detail=f"{where} must be a mapping", op_index=op_index)
    name = item.get("name")
    if not isinstance(name, str) or not name:
        raise _fail(
            source=source,
            detail=f"{where} needs a field 'name'",
            op_index=op_index,
        )
    unknown = sorted(str(key) for key in item if key not in _MODIFIABLE_FIELD_KEYS)
    if unknown:
        raise _fail(
            source=source,
            detail=f"{where} field '{name}' has unsupported keys {unknown}; "
            "patches may only tighten (required/read_only/label/options/list flags)",
            op_index=op_index,
            ref=name,
        )
    index = positions.get(name)
    if index is None:
        raise _fail(
            source=source,
            detail=f"{where} targets unknown field '{name}'",
            op_index=op_index,
            ref=name,
        )
    target = fields[index]
    if not isinstance(target, dict):
        raise _fail(
            source=source,
            detail=f"{where} base field '{name}' is not a plain mapping",
            op_index=op_index,
            ref=name,
        )
    for key, value in item.items():
        if key != "name":
            _apply_field_change(target, key, value, source=source, op_index=op_index, ref=name)


def _apply_field_change(
    target: dict[str, Any],
    key: Any,
    value: Any,
    *,
    source: str,
    op_index: int,
    ref: str,
) -> None:
    where = f"modify_fields[{op_index}] field '{ref}'"
    if key in ("type", "target", "storage"):
        from erp_core.metadata.customizations import check_tightening

        check_tightening(key, target.get(key), value, source=source, op_index=op_index, ref=ref)
        return
    if key == "required":
        if type(value) is not bool:
            raise _fail(
                source=source,
                detail=f"{where} 'required' must be true or false, got {value!r}",
                op_index=op_index,
                ref=ref,
            )
        from erp_core.metadata.customizations import check_tightening

        check_tightening(
            "required",
            target.get("required"),
            value,
            source=source,
            op_index=op_index,
            ref=ref,
        )
        target["required"] = value
        return
    if key == "read_only":
        if type(value) is not bool:
            raise _fail(
                source=source,
                detail=f"{where} 'read_only' must be true or false, got {value!r}",
                op_index=op_index,
                ref=ref,
            )
        from erp_core.metadata.customizations import check_tightening

        check_tightening(
            "read_only",
            target.get("read_only"),
            value,
            source=source,
            op_index=op_index,
            ref=ref,
        )
        target["read_only"] = value
        return
    if key == "unique":
        if type(value) is not bool:
            raise _fail(
                source=source,
                detail=f"{where} 'unique' must be true or false, got {value!r}",
                op_index=op_index,
                ref=ref,
            )
        from erp_core.metadata.customizations import check_tightening

        check_tightening(
            "unique",
            target.get("unique", target.get("unique_field")),
            value,
            source=source,
            op_index=op_index,
            ref=ref,
        )
        target["unique"] = value
        return
    if key == "permlevel":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise _fail(
                source=source,
                detail=f"{where} 'permlevel' must be an integer >= 0, got {value!r}",
                op_index=op_index,
                ref=ref,
            )
        from erp_core.metadata.customizations import check_tightening

        check_tightening(
            "permlevel",
            target.get("permlevel", 0),
            value,
            source=source,
            op_index=op_index,
            ref=ref,
        )
        target["permlevel"] = value
        return
    if key == "label":
        if not isinstance(value, str) or not value:
            raise _fail(
                source=source,
                detail=f"{where} 'label' must be a non-empty string",
                op_index=op_index,
                ref=ref,
            )
        target["label"] = value
        return
    if key in ("in_list_view", "in_filter", "ignore_user_permissions", "personal_data"):
        if type(value) is not bool:
            raise _fail(
                source=source,
                detail=f"{where} '{key}' must be true or false, got {value!r}",
                op_index=op_index,
                ref=ref,
            )
        target[key] = value
        return
    if key == "options":
        _apply_options_change(target, value, source=source, op_index=op_index, ref=ref)
        return
    raise AssertionError(f"unreachable field key {key!r} (rejected unknown keys above)")


def _apply_options_change(
    target: dict[str, Any],
    value: Any,
    *,
    source: str,
    op_index: int,
    ref: str,
) -> None:
    where = f"modify_fields[{op_index}] field '{ref}'"
    if not isinstance(value, Mapping):
        raise _fail(
            source=source,
            detail=f"{where} 'options' must be a mapping",
            op_index=op_index,
            ref=ref,
        )
    base_options = target.get("options")
    if base_options is None:
        base_options = {}
    if not isinstance(base_options, Mapping):
        raise _fail(
            source=source,
            detail=f"{where} base field has non-mapping 'options'",
            op_index=op_index,
            ref=ref,
        )
    if "choices" in value:
        new_choices = value["choices"]
        if not isinstance(new_choices, list):
            raise _fail(
                source=source,
                detail=f"{where} 'options.choices' must be a list",
                op_index=op_index,
                ref=ref,
            )
        base_choices = base_options.get("choices")
        if not isinstance(base_choices, list):
            raise _fail(
                source=source,
                detail=f"{where} narrows 'options.choices' but the base field "
                "defines no choices list",
                op_index=op_index,
                ref=ref,
            )
        from erp_core.metadata.customizations import check_tightening

        check_tightening(
            "choices", base_choices, new_choices, source=source, op_index=op_index, ref=ref
        )
    if "max_length" in value:
        new_max = value["max_length"]
        if isinstance(new_max, bool) or not isinstance(new_max, int) or new_max <= 0:
            raise _fail(
                source=source,
                detail=f"{where} 'options.max_length' must be a positive integer",
                op_index=op_index,
                ref=ref,
            )
        from erp_core.metadata.customizations import check_tightening

        check_tightening(
            "max_length",
            base_options.get("max_length"),
            new_max,
            source=source,
            op_index=op_index,
            ref=ref,
        )
    merged: dict[str, Any] = dict(base_options)
    for option_key, option_value in value.items():
        merged[option_key] = copy.deepcopy(option_value)
    target["options"] = merged


# ---------------------------------------------------------------------------
# View patches (§10.2, shared with tenant view_patch customizations in §8)
# ---------------------------------------------------------------------------


def apply_view_patch(
    view: Mapping[str, Any],
    patch: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    source: str,
) -> dict[str, Any]:
    """Apply a view patch (an operation list) to ``view``.

    ``patch`` is either a patch-file mapping (``{"target": ...,
    "operations": [...]}``) or a bare operations list -- the shape tenant
    ``view_patch`` customizations store -- so the same engine serves both.
    Neither the view nor the patch is mutated; the return value is a deep
    copy of ``view`` with every operation applied in order.
    """
    _require_source(source)
    if not isinstance(view, Mapping):
        raise _fail(source=source, detail="view must be a mapping loaded from view YAML")
    operations: list[Any]
    if isinstance(patch, Mapping):
        unknown_keys = sorted(str(key) for key in patch if key not in _VIEW_PATCH_KEYS)
        if unknown_keys:
            raise _fail(
                source=source,
                detail=f"unknown patch keys {unknown_keys}; "
                "expected only 'target' and 'operations'",
            )
        raw_operations = patch.get("operations")
        if not isinstance(raw_operations, list) or not raw_operations:
            raise _fail(source=source, detail="view patch needs a non-empty 'operations' list")
        operations = raw_operations
    elif isinstance(patch, Sequence) and not isinstance(patch, (str, bytes, bytearray)):
        operations = list(patch)
        if not operations:
            raise _fail(source=source, detail="view patch needs a non-empty operations list")
    else:
        raise _fail(
            source=source,
            detail="view patch must be a mapping with 'operations' or a list of operations",
        )

    working: dict[str, Any] = copy.deepcopy(dict(view))
    raw_layout = working.get("layout")
    if not isinstance(raw_layout, list):
        raise _fail(source=source, detail="view has no 'layout' list to patch")
    layout: list[Any] = raw_layout
    _validate_layout_shape(layout, source=source)
    duplicates = _find_duplicate_ids(layout)
    if duplicates:
        raise _fail(
            source=source,
            detail=f"base view already contains duplicate element id(s) {duplicates}",
            ref=duplicates[0],
        )

    removed: set[str] = set()
    for op_index, op in enumerate(operations):
        _apply_view_op(layout, op, source=source, op_index=op_index, removed=removed)
    return working


def _apply_view_op(
    layout: list[Any],
    op: Any,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> None:
    if not isinstance(op, Mapping):
        raise _fail(
            source=source,
            detail=f"operation {op_index} must be a mapping",
            op_index=op_index,
        )
    op_name = op.get("op")
    if op_name not in _OP_KEYS:
        raise _fail(
            source=source,
            detail=f"operation {op_index} has unknown op {op_name!r}; "
            f"expected one of {sorted(_OP_KEYS)}",
            op_index=op_index,
            ref=_op_ref(op),
        )
    allowed = _OP_KEYS[op_name]
    unknown = sorted(str(key) for key in op if key not in allowed)
    if unknown:
        raise _fail(
            source=source,
            detail=f"op '{op_name}' has unknown keys {unknown}",
            op_index=op_index,
            ref=_op_ref(op),
        )
    ref = op.get("ref")
    if not isinstance(ref, str) or not ref:
        raise _fail(
            source=source,
            detail=f"op '{op_name}' needs a non-empty 'ref' element id",
            op_index=op_index,
        )
    if op_name == "insert_before":
        parent, index, _node = _resolve_live(
            layout, ref, source=source, op_index=op_index, removed=removed
        )
        parent.insert(index, _require_new_element(op, source=source, op_index=op_index))
        _check_no_duplicates(layout, source=source, op_index=op_index, ref=ref)
    elif op_name == "insert_after":
        parent, index, _node = _resolve_live(
            layout, ref, source=source, op_index=op_index, removed=removed
        )
        parent.insert(index + 1, _require_new_element(op, source=source, op_index=op_index))
        _check_no_duplicates(layout, source=source, op_index=op_index, ref=ref)
    elif op_name == "insert_into":
        _op_insert_into(layout, op, ref, source=source, op_index=op_index, removed=removed)
    elif op_name == "move":
        _op_move(layout, op, ref, source=source, op_index=op_index, removed=removed)
    elif op_name == "replace":
        _op_replace(layout, op, ref, source=source, op_index=op_index, removed=removed)
    elif op_name == "hide":
        _op_hide(layout, ref, source=source, op_index=op_index, removed=removed)
    elif op_name == "remove":
        _op_remove(layout, ref, source=source, op_index=op_index, removed=removed)
    elif op_name == "set_props":
        _op_set_props(layout, op, ref, source=source, op_index=op_index, removed=removed)
    else:  # pragma: no cover - op_name membership checked above
        raise AssertionError(f"unreachable op {op_name!r}")


def _op_insert_into(
    layout: list[Any],
    op: Mapping[str, Any],
    ref: str,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> None:
    _parent, _index, container = _resolve_live(
        layout, ref, source=source, op_index=op_index, removed=removed
    )
    children = _container_children(container, ref, source=source, op_index=op_index)
    position: Any = op.get("position", "end")
    insert_at = _resolve_container_index(
        position, len(children), op_name="insert_into", source=source, op_index=op_index, ref=ref
    )
    children.insert(insert_at, _require_new_element(op, source=source, op_index=op_index))
    _check_no_duplicates(layout, source=source, op_index=op_index, ref=ref)


def _op_move(
    layout: list[Any],
    op: Mapping[str, Any],
    ref: str,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> None:
    target = op.get("target")
    if not isinstance(target, str) or not target:
        raise _fail(
            source=source,
            detail="op 'move' needs a non-empty 'target' element id",
            op_index=op_index,
            ref=ref,
        )
    if target == ref:
        raise _fail(
            source=source,
            detail=f"op 'move' cannot move element '{ref}' onto itself",
            op_index=op_index,
            ref=ref,
        )
    ref_parent, _ref_index, ref_node = _resolve_live(
        layout, ref, source=source, op_index=op_index, removed=removed
    )
    target_parent, _target_index, target_node = _resolve_live(
        layout, target, source=source, op_index=op_index, removed=removed
    )
    if _contains(ref_node, target_node):
        raise _fail(
            source=source,
            detail=f"op 'move' cannot move element '{ref}' into its own descendant '{target}'",
            op_index=op_index,
            ref=ref,
        )
    position: Any = op.get("position", "end")
    if position in {"before", "after"}:
        del ref_parent[_index_of(ref_parent, ref_node)]
        anchor = _index_of(target_parent, target_node)
        target_parent.insert(
            anchor if position == "before" else anchor + 1,
            ref_node,
        )
        return
    children = _container_children(target_node, target, source=source, op_index=op_index)
    insert_at = _resolve_container_index(
        position, len(children), op_name="move", source=source, op_index=op_index, ref=ref
    )
    del ref_parent[_index_of(ref_parent, ref_node)]
    children.insert(insert_at, ref_node)


def _op_replace(
    layout: list[Any],
    op: Mapping[str, Any],
    ref: str,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> None:
    parent, index, old_node = _resolve_live(
        layout, ref, source=source, op_index=op_index, removed=removed
    )
    new_node = _require_new_element(op, source=source, op_index=op_index)
    new_ids = set(_subtree_ids(new_node))
    _mark_removed(removed, old_node)
    removed.difference_update(new_ids)
    parent[index] = new_node
    _check_no_duplicates(layout, source=source, op_index=op_index, ref=ref)


def _op_hide(
    layout: list[Any],
    ref: str,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> None:
    _parent, _index, node = _resolve_live(
        layout, ref, source=source, op_index=op_index, removed=removed
    )
    holder = _props_holder(node, ref)
    if holder is None:  # pragma: no cover - resolve guarantees a holder
        raise _fail(
            source=source,
            detail=f"cannot hide element '{ref}': id is not attached to properties",
            op_index=op_index,
            ref=ref,
        )
    holder["hidden"] = True


def _op_remove(
    layout: list[Any],
    ref: str,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> None:
    parent, index, node = _resolve_live(
        layout, ref, source=source, op_index=op_index, removed=removed
    )
    _mark_removed(removed, node)
    del parent[index]


def _op_set_props(
    layout: list[Any],
    op: Mapping[str, Any],
    ref: str,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> None:
    props = op.get("props")
    if not isinstance(props, Mapping):
        raise _fail(
            source=source,
            detail="op 'set_props' needs a 'props' mapping",
            op_index=op_index,
            ref=ref,
        )
    _parent, _index, node = _resolve_live(
        layout, ref, source=source, op_index=op_index, removed=removed
    )
    holder = _props_holder(node, ref)
    if holder is None:  # pragma: no cover - resolve guarantees a holder
        raise _fail(
            source=source,
            detail=f"cannot set props on element '{ref}': id is not attached to properties",
            op_index=op_index,
            ref=ref,
        )
    if "id" in props and props["id"] != ref:
        raise _fail(
            source=source,
            detail=f"op 'set_props' may not change the id of '{ref}' (use 'replace' instead)",
            op_index=op_index,
            ref=ref,
        )
    for key, value in props.items():
        if key != "id":
            holder[key] = copy.deepcopy(value)


# ---------------------------------------------------------------------------
# Layout tree helpers
# ---------------------------------------------------------------------------


def _raw_children_slots(node: Mapping[str, Any]) -> Iterator[Any]:
    """Every value stored under a ``children`` key.

    Covers both layout shapes from ``ARCHITECTURE.md``: ``children`` next to
    the kind key (§7.4) and ``children`` inside the kind properties (§10.2).
    """
    if "children" in node:
        yield node["children"]
    for key, value in node.items():
        if key in ("id", "children"):
            continue
        if isinstance(value, dict) and "children" in value:
            yield value["children"]


def _validate_layout_shape(layout: list[Any], *, source: str) -> None:
    for position, node in enumerate(layout):
        if not isinstance(node, dict):
            raise _fail(
                source=source,
                detail=f"layout element at index {position} must be a mapping, got {node!r}",
            )
        for slot in _raw_children_slots(node):
            if not isinstance(slot, list):
                raise _fail(
                    source=source,
                    detail="layout 'children' must be a list",
                )
            _validate_layout_shape(slot, source=source)


def _children_of(node: Mapping[str, Any]) -> Iterator[list[Any]]:
    for slot in _raw_children_slots(node):
        if isinstance(slot, list):
            yield slot


def _walk_nodes(layout: list[Any]) -> Iterator[dict[str, Any]]:
    for node in layout:
        if not isinstance(node, dict):  # unreachable after validation; stay total
            continue
        yield node
        for children in _children_of(node):
            yield from _walk_nodes(children)


def _node_ids(node: Mapping[str, Any]) -> list[str]:
    """All stable ids attached to one layout element."""
    found: list[str] = []
    direct = node.get("id")
    if isinstance(direct, str) and direct and direct not in found:
        found.append(direct)
    for key, value in node.items():
        if key in ("id", "children"):
            continue
        if isinstance(value, dict):
            candidate = value.get("id")
            if isinstance(candidate, str) and candidate and candidate not in found:
                found.append(candidate)
    return found


def _kind_of(node: Mapping[str, Any], ref: str) -> str | None:
    """The kind key (``tab``/``section``/``field``/...) holding ``ref``."""
    for key, value in node.items():
        if key in ("id", "children"):
            continue
        if isinstance(value, dict) and value.get("id") == ref:
            return key
    return None


def _props_holder(node: dict[str, Any], ref: str) -> dict[str, Any] | None:
    """The mutable properties mapping that carries ``ref``'s id."""
    if node.get("id") == ref:
        return node
    for key, value in node.items():
        if key in ("id", "children"):
            continue
        if isinstance(value, dict) and value.get("id") == ref:
            return value
    return None


def _find_element(layout: list[Any], ref: str) -> tuple[list[Any], int, dict[str, Any]] | None:
    """Locate ``ref`` anywhere in the tree: ``(parent_list, index, node)``."""
    for index, node in enumerate(layout):
        if not isinstance(node, dict):  # unreachable after validation; stay total
            continue
        if ref in _node_ids(node):
            return (layout, index, node)
        for children in _children_of(node):
            found = _find_element(children, ref)
            if found is not None:
                return found
    return None


def _resolve_live(
    layout: list[Any],
    ref: str,
    *,
    source: str,
    op_index: int,
    removed: set[str],
) -> tuple[list[Any], int, dict[str, Any]]:
    found = _find_element(layout, ref)
    if found is None:
        if ref in removed:
            raise _fail(
                source=source,
                detail=f"op targets element '{ref}' which was removed by an earlier "
                f"operation in '{source}'",
                op_index=op_index,
                ref=ref,
            )
        raise _fail(
            source=source,
            detail=f"unknown ref '{ref}': no layout element has this id "
            "(element ids are stable public API: §9.6)",
            op_index=op_index,
            ref=ref,
        )
    return found


def _contains(root: dict[str, Any], target: dict[str, Any]) -> bool:
    if root is target:
        return True
    return any(
        _contains(child, target)
        for children in _children_of(root)
        for child in children
        if isinstance(child, dict)
    )


def _index_of(parent: list[Any], node: dict[str, Any]) -> int:
    """Identity-based index (``list.index`` uses ``==`` and can mismatch)."""
    for index, item in enumerate(parent):
        if item is node:
            return index
    raise AssertionError("patch engine lost track of a layout element")


def _subtree_ids(node: dict[str, Any]) -> list[str]:
    return [node_id for element in _walk_nodes([node]) for node_id in _node_ids(element)]


def _find_duplicate_ids(layout: list[Any]) -> list[str]:
    counts: dict[str, int] = {}
    for node in _walk_nodes(layout):
        for node_id in _node_ids(node):
            counts[node_id] = counts.get(node_id, 0) + 1
    return sorted(node_id for node_id, count in counts.items() if count > 1)


def _check_no_duplicates(layout: list[Any], *, source: str, op_index: int, ref: str) -> None:
    duplicates = _find_duplicate_ids(layout)
    if duplicates:
        raise _fail(
            source=source,
            detail=f"patch would create duplicate element id(s) {duplicates}; "
            "every layout id must stay unique",
            op_index=op_index,
            ref=ref,
        )


def _mark_removed(removed: set[str], node: dict[str, Any]) -> None:
    removed.update(_subtree_ids(node))


def _validate_new_subtree(element: dict[str, Any], *, source: str, op_index: int) -> None:
    for node in _walk_nodes([element]):
        if not _node_ids(node):
            raise _fail(
                source=source,
                detail="inserted element is missing an 'id'; every layout element "
                "needs a stable id so later patches can target it (§7.4)",
                op_index=op_index,
            )
        for slot in _raw_children_slots(node):
            if not isinstance(slot, list):
                raise _fail(
                    source=source,
                    detail="inserted element 'children' must be a list",
                    op_index=op_index,
                )
            for child in slot:
                if not isinstance(child, dict):
                    raise _fail(
                        source=source,
                        detail=f"inserted layout child must be a mapping, got {child!r}",
                        op_index=op_index,
                    )


def _require_new_element(op: Mapping[str, Any], *, source: str, op_index: int) -> dict[str, Any]:
    element = op.get("element")
    if not isinstance(element, dict):
        raise _fail(
            source=source,
            detail=f"op '{op.get('op')}' needs an 'element' mapping",
            op_index=op_index,
            ref=_op_ref(op),
        )
    _validate_new_subtree(element, source=source, op_index=op_index)
    return copy.deepcopy(element)


def _container_children(node: dict[str, Any], ref: str, *, source: str, op_index: int) -> list[Any]:
    for children in _children_of(node):
        return children
    if _kind_of(node, ref) == "field":
        raise _fail(
            source=source,
            detail=f"cannot insert into '{ref}': 'field' elements cannot contain children",
            op_index=op_index,
            ref=ref,
        )
    created: list[Any] = []
    node["children"] = created
    return created


def _resolve_container_index(
    position: Any,
    child_count: int,
    *,
    op_name: str,
    source: str,
    op_index: int,
    ref: str,
) -> int:
    if type(position) is int:
        if position < 0 or position > child_count:
            raise _fail(
                source=source,
                detail=f"op '{op_name}' position {position} is out of range for '{ref}' "
                f"with {child_count} children; use 'start', 'end' or 0..{child_count}",
                op_index=op_index,
                ref=ref,
            )
        return position
    if position == "start":
        return 0
    if position == "end":
        return child_count
    raise _fail(
        source=source,
        detail=f"op '{op_name}' has invalid position {position!r} for '{ref}'; "
        f"expected 'start', 'end' or an index 0..{child_count}",
        op_index=op_index,
        ref=ref,
    )
