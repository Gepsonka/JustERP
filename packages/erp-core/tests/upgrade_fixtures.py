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
- ``property_override``: tighten ``title.required`` to True.
- ``view_patch`` (form): hide a form element (form layout).
- ``view_patch`` (list): hide a list column (list view columns).
- ``naming_override``: replace the series.
- ``permission_rule``: read-only grant (permission change, tightened).
- ``record_rule``: filter to one value (validation rule shape).
- ``workflow`` / ``print_format`` / ``report`` / ``automation``: stored
  mappings with no compiler consumer (entity-scoped, never applied).
- ``theme``: user preference mapping (stored, entity-scoped).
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


def upgrade_payload_for_kind(kind: str, entity_key: str) -> Any:
    """Return a valid payload for ``kind`` targeting ``entity_key``."""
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
        return {"field": "title", "property": "required", "value": True}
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
            "export": False,
            "print": False,
        }
    if kind == "record_rule":
        return {
            "entity": entity_key,
            "roles": ["Tenant Admin"],
            "apply_to": ["read"],
            "filter": {"field": "title", "op": "=", "value": "x"},
        }
    if kind == "workflow":
        return {"workflow": "approval", "steps": ["submit", "approve"]}
    if kind == "print_format":
        return {"format": "standard", "columns": ["title", "code"]}
    if kind == "report":
        return {"report": "stock", "group_by": "title"}
    if kind == "automation":
        return {"trigger": "on_submit", "action": "notify"}
    if kind == "theme":
        # User preference: stored, entity-scoped, never applied.
        return {"preference": "compact-rows", "density": "compact"}
    raise AssertionError(f"unknown customization kind {kind!r}")


def upgrade_customizations_for(
    entity_key: str, *, form_key: str, list_key: str, kanban_key: str
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return ``(kind, target, payload)`` rows covering every registry kind.

    ``view_patch`` appears three times (form layout, list columns, kanban
    board) so every layout shape is exercised; every other kind appears
    once. Targets follow the longest-prefix rule (§8): entity key for
    entity-scoped rows, view key for view patches.
    """
    rows: list[tuple[str, str, dict[str, Any]]] = []
    for kind in CUSTOMIZATION_KINDS:
        payload = upgrade_payload_for_kind(kind, entity_key)
        validated = validate_customization_payload(
            kind, payload, source=f"upgrade-fixture ({kind})"
        )
        assert isinstance(validated, dict)
        if kind == "view_patch":
            # One row per layout shape, each hiding an element of that
            # view. The kanban row is the orphan scenario's target: v2
            # drops kanban, so exactly this row orphans.
            for target, ref in (
                # Form/list rows hide `code` elements: scenario (b) drops
                # `title`, and a patch whose view lives but whose element
                # is gone is a compile error, not an orphan (§8). The
                # kanban row hides `k_title`; v2 drops kanban so exactly
                # that row orphans.
                (form_key, "f_code"),
                (list_key, "c_code"),
                (kanban_key, "k_title"),
            ):
                payload = {"operations": [{"op": "hide", "ref": ref}]}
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
