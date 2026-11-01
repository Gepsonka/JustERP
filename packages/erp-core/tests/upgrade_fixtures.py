"""Representative upgrade customizations (issue #42, §8).

Reusable builder for the upgrade suite: one customization of every kind
the registry knows, so a new ``CUSTOMIZATION_KINDS`` entry fails the
coverage test until this fixture is extended. The ``scratch_module``
fixture in ``test_customization_layers.py`` (issue #16) remains the
canonical 7-kind DB builder; this module reuses its entity/view names
(``title``/``code``/``priority``, ``form``/``list``/``kanban``) and its
tightening shapes so the two fixtures never drift apart.

Kind coverage (11 kinds):

- ``custom_field``: select with a default (exercises options + default).
- ``property_override``: tighten ``title.required`` to True, plus a
  free ``title.label`` rename (issue #41: the field manager writes
  renames as label overrides).
- ``view_patch`` (form): rename + reorder + hide form elements — the
  op shapes the #41 layout editor emits (``set_props``, ``move``,
  ``hide``).
- ``view_patch`` (list): rename + reorder + hide list columns.
- ``naming_override``: replace the series.
- ``permission_rule``: read-only grant (permission change, tightened).
- ``record_rule``: filter to one value (validation rule shape).
- ``workflow``: a minimal approval flow (Draft -> Approved) compiled into
  the entity document (§16); tenant replacement runs under the ceiling.
- ``print_format`` / ``report`` / ``automation``: stored mappings with no
  compiler consumer (entity-scoped, never applied).
- ``theme``: user preference mapping (stored, entity-scoped).
- ``string_override`` (issue 254): per-language entity label
  (``<entity>.label``), resolved at the metadata edge, never compiled.
"""

from __future__ import annotations

from typing import Any, Final

from erp_core.metadata.customizations import (
    CUSTOMIZATION_KINDS,
    validate_customization_payload,
)

__all__ = [
    "UPGRADE_ENTITY_FIELDS",
    "assert_covers_registry",
    "upgrade_customizations_for",
    "upgrade_payload_for_kind",
]

#: v1 field list shared with the #16 scratch module.
UPGRADE_ENTITY_FIELDS: Final = ("title", "code", "priority")


def upgrade_payload_for_kind(kind: str, entity_key: str, *, field: str = "title") -> Any:
    """Return a valid payload for ``kind`` targeting ``entity_key``.

    ``field`` binds the field-backed payloads (property override,
    record filter) so the previous-release flow can target a real
    entity; the scratch Widget default keeps the v1/v2 scenarios stable.
    """
    if kind == "custom_field":
        # Select with a default: covers options and default in one row.
        return {
            "name": "x_topic",
            "type": "select",
            "label": "Topic",
            "options": {"choices": ["a", "b"]},
            "default": "a",
            "in_list_view": True,
        }
    if kind == "property_override":
        # Tighten: optional -> required (always allowed by §8).
        return {"field": field, "property": "required", "value": True}
    if kind == "view_patch":
        return {"operations": [{"op": "hide", "ref": "f_title"}]}
    if kind == "naming_override":
        return {"series": "SCR-.#####"}
    if kind == "permission_rule":
        return {
            "entity": entity_key,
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
            "entity": entity_key,
            "roles": ["Tenant Admin"],
            "apply_to": ["read"],
            "filter": {"field": field, "op": "=", "value": "x"},
        }
    if kind == "workflow":
        return {
            "workflow": "approval",
            "states": [
                {"name": "Draft", "docstatus": 0, "edit_roles": ["Tenant Admin"]},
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
    if kind == "print_format":
        return {"format": "standard", "columns": ["title", "code"]}
    if kind == "report":
        return {"report": "stock", "group_by": "title"}
    if kind == "automation":
        return {"trigger": "on_submit", "action": "notify"}
    if kind == "theme":
        # Tenant theme override: stored under target "theme", validated by
        # the theme engine (issue 109) — a radius-only change passes every
        # grammar and contrast rule.
        return {"extends": "justerp", "radius": {"radius-md": "12px"}}
    if kind == "string_override":
        # Per-language entity label (issue 254): edge-resolved, so the
        # compiled document never carries it.
        return {"language": "de", "value": "Mandanten-Widget"}
    raise AssertionError(f"unknown customization kind {kind!r}")


def upgrade_customizations_for(
    entity_key: str,
    *,
    form_key: str,
    list_key: str,
    kanban_key: str | None = None,
    field: str = "title",
    form_element: str = "f_code",
    list_element: str = "c_code",
    kanban_element: str = "k_title",
    custom_field_name: str = "x_topic",
    form_move_target: str | None = None,
    list_move_target: str | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return ``(kind, target, payload)`` rows covering every registry kind.

    ``view_patch`` appears once per given layout (form, list, and kanban
    when ``kanban_key`` is set) so every layout shape is exercised; every
    other kind appears once, except ``property_override`` which appears
    twice (a tighten plus a free rename). Targets follow the
    longest-prefix rule (§8): entity key for entity-scoped rows, view key
    for view patches. The ``field``/element names bind the fixture to a
    real entity for the previous-release flow (defaults target the scratch
    Widget). ``form_move_target``/``list_move_target`` add a ``move`` op
    against a second element the caller knows survives the upgrade; when
    omitted (the previous-release flow, which only discovers one element
    per layout) the rows stay hide + rename.
    """
    rows: list[tuple[str, str, dict[str, Any]]] = []
    for kind in CUSTOMIZATION_KINDS:
        payload = upgrade_payload_for_kind(kind, entity_key, field=field)
        validated = validate_customization_payload(
            kind, payload, source=f"upgrade-fixture ({kind})"
        )
        assert isinstance(validated, dict)
        if kind == "custom_field":
            validated = dict(validated)
            validated["name"] = custom_field_name
            rows.append((kind, entity_key, validated))
            continue
        if kind == "string_override":
            # The entity label path (never the bare entity key) so
            # orphan detection sees it as metadata-bound.
            rows.append((kind, f"{entity_key}.label", dict(validated)))
            continue
        if kind == "property_override":
            rows.append((kind, entity_key, dict(validated)))
            # A free rename on the same field: proves rename overrides
            # survive upgrades and orphan together with the tighten when
            # the field is dropped (issue #41).
            rename = validate_customization_payload(
                kind,
                {"field": field, "property": "label", "value": "Tenant label"},
                source=f"upgrade-fixture ({kind})",
            )
            assert isinstance(rename, dict)
            rows.append((kind, entity_key, dict(rename)))
            continue
        if kind == "view_patch":
            # One row per layout shape. The kanban row is the orphan
            # scenario's target: v2 drops kanban, so exactly this row
            # orphans (a patch whose view lives but whose element is
            # gone is a compile error, not an orphan — §8 — so the
            # form/list rows only touch elements that survive the
            # upgrade). The form/list rows carry the op shapes the #41
            # layout editor emits: rename (set_props), reorder (move),
            # hide — in that order, since hiding retires the element.
            layouts = [
                (form_key, form_element, form_move_target),
                (list_key, list_element, list_move_target),
            ]
            if kanban_key is not None:
                layouts.append((kanban_key, kanban_element, None))
            for target, ref, move_target in layouts:
                operations: list[dict[str, Any]] = [
                    {
                        "op": "set_props",
                        "ref": ref,
                        "props": {"label": "Tenant label"},
                    },
                ]
                if move_target is not None and move_target != ref:
                    operations.append(
                        {
                            "op": "move",
                            "ref": ref,
                            "target": move_target,
                            "position": "before",
                        }
                    )
                operations.append({"op": "hide", "ref": ref})
                payload = {"operations": operations}
                validated = validate_customization_payload(
                    kind, payload, source=f"upgrade-fixture ({kind})"
                )
                assert isinstance(validated, dict)
                rows.append((kind, target, dict(validated)))
            continue
        elif kind in ("permission_rule", "record_rule"):
            rows.append((kind, entity_key, dict(validated)))
        else:
            rows.append((kind, entity_key, dict(validated)))
    return rows


def assert_covers_registry(kinds: list[str]) -> None:
    """Assert ``kinds`` covers every registry kind (fails on new kinds)."""
    missing = [kind for kind in CUSTOMIZATION_KINDS if kind not in kinds]
    extra = [kind for kind in kinds if kind not in CUSTOMIZATION_KINDS]
    assert not missing, f"upgrade fixture missing kinds {missing}; extend it"
    assert not extra, f"upgrade fixture has unknown kinds {extra}"
