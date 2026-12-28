"""Tenant customization layers (``ARCHITECTURE.md`` §8).

One home for everything a customization row needs: the explicit kind
registry with a payload validator per kind, the tighten-only rule table
shared by the compile step and write-time checks, and orphan detection
for targets an upgrade removed.

Kinds (``meta.customization.kind`` check constraint): ``custom_field``,
``property_override``, ``view_patch``, ``naming_override``,
``permission_rule``, ``record_rule`` and ``workflow`` have a consumer and
a schema below; ``print_format``, ``report`` and ``automation`` and
``theme`` are accepted as mappings but have no compiler consumer yet —
they are stored, never silently applied to something else, and reported
by ``erp metadata orphans`` like any other row. ``string_override``
(issue #254) carries per-language labels resolved at the API edge, not
by the compiler, so the compiled cache stays language-neutral.

Tightening (``ARCHITECTURE.md`` §8 safety rules): a tenant can never
loosen a module constraint. The rule for every overridable property
lives in :data:`TIGHTENING_RULES` as ``(direction, validator)`` and is
enforced in both places through :func:`check_tightening` — the patch
engine calls it at compile time (``patches.py``) and writers call it at
write time after fetching the base field.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Final

from erp_core import errors
from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.names import BUILDER, is_custom
from erp_core.custom_values import default_problem
from erp_core.data.writes import NOW, Coalesce, update
from erp_core.i18n.catalog import LocalizedText
from erp_core.i18n.metadata_labels import select_choices
from erp_core.i18n.registry import canonical_tag, find_language
from erp_core.metadata.patches import FIELD_TYPES
from erp_core.metadata.theme import validate_theme_override
from erp_core.outbox import emit_event
from erp_core.tables import CUSTOMIZATION

if TYPE_CHECKING:
    import asyncpg

__all__ = [
    "CONSUMED_KINDS",
    "CUSTOMIZATION_KINDS",
    "ROW_COLUMN_NAMES",
    "TIGHTENING_RULES",
    "WORKFLOW_INVALID_EVENT",
    "WORKFLOW_STEPS_EVENT",
    "announce_new_steps",
    "check_permission_ceiling",
    "check_tightening",
    "find_orphan_reason",
    "load_module_steps",
    "load_patch_fields",
    "refresh_orphan_flags",
    "validate_customization_payload",
    "validate_property_override_value",
]


#: Every kind the ``meta.customization`` check constraint accepts (§8).
CUSTOMIZATION_KINDS: Final = (
    "custom_field",
    "property_override",
    "view_patch",
    "naming_override",
    "permission_rule",
    "record_rule",
    "workflow",
    "print_format",
    "report",
    "automation",
    "theme",
    "string_override",
)

#: Kinds the compiler or the permission engine consumes today. The rest
#: are stored and listed but never applied.
CONSUMED_KINDS: Final = frozenset(
    {
        "custom_field",
        "property_override",
        "view_patch",
        "naming_override",
        "permission_rule",
        "record_rule",
        "workflow",
    }
)

#: Outbox event of an upgrade that left a tenant's workflow invalid, once per
#: time it happens (payload: ``entity``, ``reason``). The notifications module
#: tells the administrators.
WORKFLOW_INVALID_EVENT: Final = "core.workflow_invalid"

#: Outbox event of an upgrade whose module workflow gained steps that the
#: tenant's own copy lacks (payload: ``entity``, ``steps``).
WORKFLOW_STEPS_EVENT: Final = "core.workflow_steps_offered"

_FIELD_NAME: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Names a row of a table takes for itself, so no custom field of a row type has one.
ROW_COLUMN_NAMES: Final = frozenset(
    {"idx", "parent_id", "parent_field", "parent", "parentfield", "parenttype"}
)

#: Field properties a ``property_override`` may name. Structural
#: properties (``type``, ``target``, ``storage``) are listed too so they
#: fail with an immutability error instead of "unknown property".
OVERRIDABLE_FIELD_PROPERTIES: Final = frozenset(
    {
        "label",
        "required",
        "read_only",
        "unique",
        "permlevel",
        "default",
        "options",
        "max_length",
        "in_list_view",
        "in_filter",
        "ignore_user_permissions",
        "type",
        "target",
        "storage",
    }
)


def _fail(source: str, detail: str, *, field_name: str = "payload") -> errors.ValidationError:
    return errors.ValidationError(
        f"{source}: {detail}",
        field_errors=[{"field": field_name, "message": detail}],
    )


def validate_customization_payload(
    kind: str, payload: Any, *, source: str
) -> dict[str, Any] | list[Any]:
    """Validate one customization payload structurally (no DB, pure).

    Rejects unknown kinds and malformed payloads with an error naming
    the kind and the property, so writers fail fast instead of at
    compile time. Returns the payload as a plain dict. Tightening
    against the base field is a separate step (:func:`check_tightening`)
    because it needs the module's base row.
    """
    if kind not in CUSTOMIZATION_KINDS:
        raise _fail(
            source,
            f"unknown customization kind {kind!r}; expected one of {sorted(CUSTOMIZATION_KINDS)}",
            field_name="kind",
        )
    if kind == "custom_field":
        return _validate_custom_field(payload, source=source)
    if kind == "property_override":
        return _validate_property_override(payload, source=source)
    if kind == "view_patch":
        return _validate_view_patch(payload, source=source)
    if kind == "naming_override":
        return _validate_naming_override(payload, source=source)
    if kind == "permission_rule":
        return _validate_permission_rule(payload, source=source)
    if kind == "record_rule":
        return _validate_record_rule(payload, source=source)
    if kind == "workflow":
        return _validate_workflow(payload, source=source)
    if kind == "theme":
        return _validate_theme(payload, source=source)
    if kind == "string_override":
        return _validate_string_override(payload, source=source)
    if not isinstance(payload, Mapping) or not payload:
        raise _fail(source, f"{kind} payload must be a non-empty mapping")
    return dict(payload)


def _validate_string_override(payload: Any, *, source: str) -> dict[str, Any]:
    """Validate a per-language label/string override (issue #254).

    ``target`` is a metadata label path
    (``crm.Customer.fields.customer_name.label``) or a catalog key
    (``shell.nav.home``); the payload carries ``{language, value}``. The
    language must be a supported catalog language (pseudo-locales only
    when the tenant explicitly allows them — the API checks the tenant
    list; structural validation accepts any registry code). Display-only:
    labels cannot loosen module constraints, so the §8 ceiling needs no
    tightening rule here — writes stay tenant-admin only via the API.
    """
    if not isinstance(payload, Mapping):
        raise _fail(source, "string_override payload must be a mapping")
    language = payload.get("language")
    if not isinstance(language, str) or find_language(language) is None:
        raise _fail(
            source,
            f"string_override needs 'language' to be a supported language, got {language!r}",
            field_name="language",
        )
    value = payload.get("value")
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise _fail(
            source,
            "string_override needs 'value' to be a non-empty string (max 2000 chars)",
            field_name="value",
        )
    return {"language": canonical_tag(language), "value": value}


def _string_override_orphan(
    target: str | None,
    payload: Mapping[str, Any] | None,
    entity_active: bool,
    active_fields: set[str],
    active_views: set[str],
) -> str | None:
    """Orphan reason for a ``string_override`` target, or ``None`` when live."""
    _ = payload
    if target is None:
        return "string_override names no target"
    if ".fields." in target or ".views." in target or target.endswith(".label"):
        if not entity_active:
            return f"entity {target!r} no longer exists"
        field = _override_field(target)
        if field is not None and field not in active_fields:
            return f"field {field!r} no longer exists on {target!r}"
        view = _override_view(target)
        if view is not None and view not in active_views:
            return f"view {view!r} no longer exists"
    return None


def _override_field(target: str) -> str | None:
    marker = ".fields."
    if marker not in target:
        return None
    return target.split(marker, 1)[1].split(".", 1)[0] or None


def _override_view(target: str) -> str | None:
    marker = ".views."
    if marker not in target:
        return None
    return target.split(marker, 1)[1].split(".", 1)[0] or None


def _validate_workflow(payload: Any, *, source: str) -> dict[str, Any]:
    """Validate a tenant workflow replacement (issue #44, §16).

    Structural validation only (the same schema and semantic rules as
    module YAML); the ceiling against the module's workflow needs the
    base row and runs at compile time (:func:`check_workflow_ceiling`).
    """
    from erp_core.metadata.workflows import normalize_workflow

    if not isinstance(payload, Mapping) or not payload:
        raise _fail(source, "workflow payload must be a non-empty mapping")
    try:
        normalized = normalize_workflow(payload, source=source)
    except errors.ValidationError as exc:
        raise errors.ValidationError(
            f"{source}: {exc}", field_errors=exc.field_errors or None
        ) from exc
    return dict(normalized)


def _validate_theme(payload: Any, *, source: str) -> dict[str, Any]:
    """Validate a tenant theme override (issue #109).

    Runs the shared token grammar + contrast rules (the same vectors as
    the TypeScript editor), so the API rejects what the editor rejects
    and reports every problem at once.
    """
    try:
        validate_theme_override(payload)
    except errors.ValidationError as exc:
        raise errors.ValidationError(
            f"{source}: {exc}",
            path=exc.path,
            field_errors=exc.field_errors,
        ) from exc
    if not isinstance(payload, Mapping):
        raise _fail(source, "theme payload must be a mapping")
    return dict(payload)


def _validate_custom_field(payload: Any, *, source: str) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise _fail(source, "custom_field payload must be a mapping")
    name = payload.get("name")
    if not isinstance(name, str) or _FIELD_NAME.match(name) is None:
        raise _fail(source, f"custom_field needs a valid field name, got {name!r}")
    field_type = payload.get("type")
    if not isinstance(field_type, str) or field_type not in FIELD_TYPES:
        raise _fail(
            source,
            f"custom_field {name!r} has unknown type {field_type!r}; "
            f"expected one of {sorted(FIELD_TYPES)}",
        )
    label = payload.get("label", name)
    if not isinstance(label, str) or not label:
        raise _fail(source, f"custom_field {name!r} label must be a non-empty string")
    options = payload.get("options", {})
    if not isinstance(options, Mapping):
        raise _fail(source, f"custom_field {name!r} options must be a mapping")
    for flag in (
        "required",
        "read_only",
        "in_list_view",
        "in_filter",
        "ignore_user_permissions",
        "personal_data",
    ):
        if flag in payload and type(payload[flag]) is not bool:
            raise _fail(source, f"custom_field {name!r} {flag!r} must be true or false")
    problem = default_problem(field_type, payload.get("default"), select_choices(options))
    if problem is not None:
        message = f"custom_field {name!r} default: {problem}"
        raise errors.ValidationError(
            f"{source}: {message}", field_errors=[{"field": "default", "message": message}]
        )
    return dict(payload)


def _validate_property_override(payload: Any, *, source: str) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise _fail(source, "property_override payload must be a mapping")
    prop = payload.get("property")
    if not isinstance(prop, str) or prop not in OVERRIDABLE_FIELD_PROPERTIES:
        raise _fail(
            source,
            f"property_override needs 'property' to be one of "
            f"{sorted(OVERRIDABLE_FIELD_PROPERTIES)}, got {prop!r}",
            field_name="property",
        )
    if "value" not in payload:
        raise _fail(source, "property_override payload needs a 'value'", field_name="value")
    field_name = payload.get("field")
    if field_name is None:
        if prop != "label":
            raise _fail(
                source,
                "an entity-level override (no 'field') may only set the 'label'",
                field_name="property",
            )
        validate_property_override_value(prop, payload["value"], source=source)
        return dict(payload)
    if not isinstance(field_name, str) or not field_name:
        raise _fail(
            source, "property_override 'field' must be a non-empty string", field_name="field"
        )
    validate_property_override_value(prop, payload["value"], source=source)
    return dict(payload)


def validate_property_override_value(prop: str, value: Any, *, source: str) -> None:
    """Check one override value's shape (tightening needs the base row too)."""
    if prop in (
        "required",
        "read_only",
        "in_list_view",
        "in_filter",
        "unique",
        "ignore_user_permissions",
    ):
        if type(value) is not bool:
            raise _fail(source, f"property_override {prop!r} must be true or false")
    elif prop == "permlevel":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise _fail(source, "property_override 'permlevel' must be an integer >= 0")
    elif prop == "max_length":
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise _fail(source, "property_override 'max_length' must be a positive integer")
    elif prop == "label":
        if not isinstance(value, str) or not value:
            raise _fail(source, "property_override 'label' must be a non-empty string")
    elif prop == "options":
        if not isinstance(value, Mapping):
            raise _fail(source, "property_override 'options' must be a mapping")
    elif prop in ("type", "target", "storage", "default"):
        pass  # shape-free here; tightening decides (immutable or free)
    else:  # pragma: no cover - registry membership checked by the caller
        raise _fail(source, f"unknown overridable property {prop!r}")


def _validate_view_patch(payload: Any, *, source: str) -> dict[str, Any] | list[Any]:
    from erp_core.metadata.patches import VIEW_OPS

    operations: Any = payload.get("operations") if isinstance(payload, Mapping) else payload
    if isinstance(payload, Mapping) and "operations" not in payload:
        raise _fail(source, "view_patch payload needs an 'operations' list")
    if not isinstance(operations, list) or not operations:
        raise _fail(source, "view_patch payload needs a non-empty 'operations' list")
    for index, op in enumerate(operations):
        if not isinstance(op, Mapping):
            raise _fail(source, f"view_patch operations[{index}] must be a mapping")
        op_name = op.get("op")
        if op_name not in VIEW_OPS:
            raise _fail(
                source,
                f"view_patch operations[{index}] has unknown op {op_name!r}; "
                f"expected one of {sorted(VIEW_OPS)}",
            )
        ref = op.get("ref")
        if not isinstance(ref, str) or not ref:
            raise _fail(
                source, f"view_patch operations[{index}] needs a non-empty 'ref' element id"
            )
    return dict(payload) if isinstance(payload, Mapping) else list(payload)


def _validate_naming_override(payload: Any, *, source: str) -> dict[str, Any]:
    from erp_core.naming import validate_naming_rule

    if not isinstance(payload, Mapping):
        raise _fail(source, "naming_override payload must be a mapping")
    try:
        validate_naming_rule(payload, source=source)
    except errors.ValidationError as exc:
        raise _fail(source, str(exc)) from exc
    return dict(payload)


def _validate_permission_rule(payload: Any, *, source: str) -> dict[str, Any]:
    from erp_core.permissions import _parse_tenant_permission_rule

    if not isinstance(payload, Mapping):
        raise _fail(source, "permission_rule payload must be a mapping")
    try:
        _parse_tenant_permission_rule(payload, source=source)
    except errors.ValidationError as exc:
        raise errors.ValidationError(
            f"{source}: {exc}", field_errors=exc.field_errors or None
        ) from exc
    return dict(payload)


def _validate_record_rule(payload: Any, *, source: str) -> dict[str, Any]:
    from erp_core.permissions import _parse_tenant_record_rule

    if not isinstance(payload, Mapping):
        raise _fail(source, "record_rule payload must be a mapping")
    try:
        _parse_tenant_record_rule(payload, source=source)
    except errors.ValidationError as exc:
        raise errors.ValidationError(
            f"{source}: {exc}", field_errors=exc.field_errors or None
        ) from exc
    return dict(payload)


@dataclass(frozen=True, slots=True)
class TighteningRule:
    """One row of the tighten-only table (§8): what a tenant may change."""

    direction: str  # "tighten_only" | "immutable" | "free"
    description: str


#: The tighten-only table: property -> rule. ``tighten_only`` means the
#: tenant may move the value towards more restrictive and never back;
#: ``immutable`` rejects any change; ``free`` (labels, flags that only
#: affect display, defaults) accepts anything well-shaped.
TIGHTENING_RULES: Final[dict[str, TighteningRule]] = {
    "required": TighteningRule("tighten_only", "a tenant may require an optional field"),
    "read_only": TighteningRule("tighten_only", "a tenant may lock an editable field"),
    "unique": TighteningRule("tighten_only", "a tenant may add a uniqueness constraint"),
    "permlevel": TighteningRule("tighten_only", "a tenant may raise a field's permlevel"),
    "max_length": TighteningRule("tighten_only", "a tenant may lower a field's max_length"),
    "choices": TighteningRule("tighten_only", "a tenant may narrow a select's choices"),
    "type": TighteningRule("immutable", "a tenant may not change a field's type"),
    "target": TighteningRule("immutable", "a tenant may not retarget a link or table field"),
    "storage": TighteningRule("immutable", "a tenant may not change a field's storage"),
    "label": TighteningRule("free", "labels never constrain writes"),
    "default": TighteningRule("free", "defaults never constrain writes"),
    "options": TighteningRule("free", "option details other than choices/max_length are free"),
    "in_list_view": TighteningRule("free", "list visibility never constrains writes"),
    "in_filter": TighteningRule("free", "filter visibility never constrains writes"),
    "ignore_user_permissions": TighteningRule(
        "free", "tenant admins scope their own user-permission enforcement"
    ),
}


def check_tightening(
    prop: str,
    base: Any,
    new: Any,
    *,
    source: str,
    op_index: int | None = None,
    ref: str | None = None,
) -> None:
    """Enforce one tighten-only rule; the shared compile/write function.

    Called by the patch engine at compile time and by writers at write
    time after fetching the base field, so both paths reject the same
    loosenings with an error naming the property. ``max_length`` and
    ``choices`` live inside ``options`` but are addressed by their own
    property names here; the patch engine maps them across.
    """
    from erp_core.metadata.patches import PatchError

    def _refused(detail: str) -> PatchError:
        return PatchError(f"[{source}] {detail}", source=source, op_index=op_index, ref=ref)

    rule = TIGHTENING_RULES.get(prop)
    if rule is None:
        raise _refused(
            f"property {prop!r} cannot be overridden (overridable: {sorted(TIGHTENING_RULES)})"
        )
    if rule.direction == "free":
        return
    if rule.direction == "immutable":
        if new != base:
            raise _refused(
                f"property {prop!r} is structural and cannot be changed "
                f"(was {base!r}, patch says {new!r})"
            )
        return
    if prop == "required" and base is True and new is not True:
        raise _refused(
            "may not make required field optional (customizations may tighten, never loosen: §8)"
        )
    if prop == "read_only" and base is True and new is not True:
        raise _refused("may not make read-only field writable (§8)")
    if prop == "unique" and base is True and new is not True:
        raise _refused("may not turn off a unique constraint (§8)")
    if prop == "permlevel" and isinstance(new, int) and isinstance(base, int) and new < base:
        raise _refused(f"may not lower permlevel {base} to {new} (§8)")
    if prop == "max_length" and isinstance(new, int) and isinstance(base, int) and new > base:
        raise _refused(f"may not raise max_length {base} to {new} (§8)")
    if prop == "choices":
        base_choices = base if isinstance(base, list) else []
        new_choices = new if isinstance(new, list) else []
        widened = [choice for choice in new_choices if choice not in base_choices]
        if widened and isinstance(base, list):
            raise _refused(
                f"may not widen choices beyond {base_choices!r}; "
                f"{widened!r} is not defined on the base field (§8)"
            )


def find_orphan_reason(
    *,
    kind: str,
    target: str | None,
    payload: Mapping[str, Any] | None,
    entity_active: bool,
    active_fields: set[str],
    active_views: set[str],
) -> str | None:
    """Return why a customization is orphaned, or None when it still applies.

    Pure (no I/O) so the upgrade hook, ``compile --check`` and the
    compiler share one definition of "points at something gone". A
    customization whose entity itself is gone is always orphaned;
    otherwise the field or view it targets must still exist.
    """
    if kind == "theme":
        return None  # tenant-scoped, served by the theme API; never entity-bound
    if not entity_active:
        return f"entity {target!r} no longer exists"
    if kind == "custom_field":
        return None  # adds its own field; dies with the entity only
    if kind == "property_override":
        field_name = payload.get("field") if isinstance(payload, Mapping) else None
        if field_name is None:
            return None  # entity label override; dies with the entity only
        if str(field_name) not in active_fields:
            return f"field {str(field_name)!r} no longer exists on {target!r}"
        return None
    if kind == "view_patch":
        candidates: list[str] = []
        if isinstance(payload, Mapping) and payload.get("target") is not None:
            candidates.append(str(payload["target"]))
        if target is not None:
            candidates.append(str(target))
        if not candidates:
            return "view_patch names no view"
        if not any(candidate in active_views for candidate in candidates):
            return f"view {(candidates[0])!r} no longer exists"
        return None
    if kind in ("permission_rule", "record_rule"):
        return None  # the permission engine ANDs rules; a gone entity dies above
    if kind == "naming_override":
        return None  # replaces the entity rule; dies with the entity only
    if kind == "workflow":
        # Whether it still applies depends on the module's workflow and the
        # tenant's fields: the compiler judges it (``workflow_problem``).
        return None
    if kind == "string_override":
        # Metadata-path targets orphan when their entity/field/view is
        # gone; catalog-key targets (shell.nav.home) never orphan — they
        # are resolved by key, not by metadata.
        return _string_override_orphan(target, payload, entity_active, active_fields, active_views)
    return None  # print_format/report/automation/theme: entity-scoped only


def check_permission_ceiling(
    granted: frozenset[str],
    requested: frozenset[str],
    *,
    entity_key: str,
    role: str,
    source: str,
) -> None:
    """Reject a tenant permission grant above the module's ceiling (§8).

    ``granted`` is the module's rights for one (entity, role, permlevel)
    row, ``requested`` the tenant's ``permission_rule`` rights for the same
    key. Anything the module never granted stays denied: the request must
    be a subset, otherwise the extra rights are rejected naming each one.
    Writers fetch the module row and call this at write time; the request
    path additionally intersects (``apply_tenant_permission_rules``), so a
    stale row can never escalate. An empty module grant means the tenant
    rule adds nothing — it is accepted and ignored, not an error, because
    the role simply has no access to narrow.
    """
    extra = requested - granted
    if extra:
        raise errors.ValidationError(
            f"{source}: permission_rule for role {role!r} on {entity_key!r} grants "
            f"{sorted(extra)} which the module never granted "
            "(customizations may tighten, never loosen: §8)",
            field_errors=[
                {"field": right, "message": "the module never granted this right"}
                for right in sorted(extra)
            ],
        )


def _resolve_entity(target: str | None, entity_keys: set[str]) -> str | None:
    """Longest-prefix entity match for a customization target (§8).

    The target names an entity (custom fields, overrides) or a view of one
    (``"<entity>.form"``); the longest entity key that equals the target
    or prefixes it with a dot wins, mirroring the ``meta_changed`` trigger
    in migration ``0021``. Returns None when nothing matches.
    """
    if not target:
        return None
    candidates = [key for key in entity_keys if target == key or target.startswith(key + ".")]
    return max(candidates, key=len) if candidates else None


async def load_patch_fields(connection: Any) -> dict[str, dict[str, set[str]]]:
    """The fields module patches add: module -> entity -> field names.

    They exist for the tenants that enabled the module, and are not in
    ``meta.field``: a check of that table alone takes an override that locks
    one for orphaned, and the lock falls away (#424).
    """
    rows = await connection.fetch(
        "select p.module, p.target, fld->>'name' as name from meta.patch p"
        " cross join lateral jsonb_array_elements("
        " case when jsonb_typeof(p.payload->'add_fields') = 'array'"
        " then p.payload->'add_fields' else '[]'::jsonb end) as fld"
        " where p.is_active and p.kind = 'entity_patch'"
    )
    fields: dict[str, dict[str, set[str]]] = {}
    for row in rows:
        entities = fields.setdefault(str(row["module"]), {})
        entities.setdefault(str(row["target"]), set()).add(str(row["name"]))
    return fields


async def _workflow_problem(
    connection: Any, *, tenant_id: Any, entity_key: str
) -> LocalizedText | None:
    """What the compiler finds wrong with the tenant's workflow for one entity."""
    from erp_core.db import EngineTransaction
    from erp_core.metadata.compiler import get_compiled_entity

    compiled, _ = await get_compiled_entity(
        EngineTransaction(connection, tenant_id=tenant_id),
        tenant_id=tenant_id,
        entity_key=entity_key,
    )
    return compiled.workflow_problem


async def load_module_steps(connection: Any) -> dict[str, set[tuple[str, str]]]:
    """The steps of every module workflow, as ``(from, name)`` per entity."""
    import json as _json

    rows = await connection.fetch(
        "select entity_key, definition from meta.workflow where is_active"
    )
    steps: dict[str, set[tuple[str, str]]] = {}
    for row in rows:
        raw = row["definition"]
        definition = _json.loads(raw) if isinstance(raw, str) else raw
        steps[str(row["entity_key"])] = {
            (str(item["from"]), str(item["name"])) for item in definition["transitions"]
        }
    return steps


async def announce_new_steps(
    connection: Any, before: Mapping[str, set[tuple[str, str]]]
) -> list[dict[str, Any]]:
    """Tell tenants with their own copy which steps this upgrade added to the module's workflow.

    ``before`` is :func:`load_module_steps` from before the upgrade, so each
    step is announced once. The copy keeps working without it. An invalid
    copy is left out: its administrators hear about that instead.
    """
    from erp_core.db import EngineTransaction
    from erp_core.metadata.compiler import get_compiled_entity
    from erp_core.metadata.workflows import step_label

    gained = {
        entity: steps - before[entity]
        for entity, steps in (await load_module_steps(connection)).items()
        if entity in before and steps - before[entity]
    }
    announced: list[dict[str, Any]] = []
    for row in await connection.fetch(
        "select tenant_id, target from meta.customization"
        " where kind = 'workflow' and target = any($1::text[]) order by tenant_id, target",
        sorted(gained),
    ):
        entity = str(row["target"])
        try:
            compiled, _ = await get_compiled_entity(
                EngineTransaction(connection, tenant_id=row["tenant_id"]),
                tenant_id=row["tenant_id"],
                entity_key=entity,
            )
        except errors.ValidationError:
            continue  # another layer broke the entity: the compile check reports it
        steps = [
            step_label(step)
            for step in compiled.workflow_offers
            if (step["from"], step["name"]) in gained[entity]
        ]
        if not steps or compiled.workflow_problem is not None:
            continue
        await emit_event(
            connection,
            tenant_id=row["tenant_id"],
            event_type=WORKFLOW_STEPS_EVENT,
            payload={"entity": entity, "steps": steps},
            records=(),
        )
        announced.append({"tenant_id": str(row["tenant_id"]), "target": entity, "steps": steps})
    return announced


async def refresh_orphan_flags(connection: asyncpg.Connection) -> dict[str, list[dict[str, Any]]]:
    """Flag orphaned customizations and revive restored ones (platform-wide).

    Runs as part of ``erp modules upgrade`` after the metadata sync: every
    ``meta.customization`` row is checked with :func:`find_orphan_reason`
    against the active catalog, flags are flipped in both directions, and
    the changed rows are returned as ``{"orphaned": [...], "revived":
    [...]}`` (each with ``id``, ``tenant_id``, ``target``, ``kind`` and the
    reason) so the CLI can report them. Takes an owner-level connection
    (sees every tenant); pure classification lives in
    :func:`find_orphan_reason` so ``compile --check`` shares the definition
    without writing.
    """
    import json as _json

    from erp_core.kernel import KERNEL_NAME

    active_entities = {
        str(row["key"])
        for row in await connection.fetch("select key from meta.entity where is_active")
    }
    fields_by_entity: dict[str, set[str]] = {}
    for row in await connection.fetch(
        "select entity_key, fieldname from meta.field where is_active"
    ):
        fields_by_entity.setdefault(str(row["entity_key"]), set()).add(str(row["fieldname"]))
    active_views = {
        str(row["key"])
        for row in await connection.fetch("select key from meta.view where is_active")
    }
    patch_fields = await load_patch_fields(connection)
    enabled: dict[str, set[str]] = {}
    for row in await connection.fetch(
        "select tenant_id, module from meta.tenant_module where state = 'enabled'"
    ):
        enabled.setdefault(str(row["tenant_id"]), set()).add(str(row["module"]))
    # A workflow is judged on the compiled entity, so on the flags of the other
    # rows: they come first. An override not flagged yet would break the entity,
    # and a working workflow would be flagged for it (#503).
    rows = await connection.fetch(
        "select id, tenant_id, target, kind, payload, is_orphaned from meta.customization"
        " order by kind = 'workflow', tenant_id, created_at, id"
    )
    orphaned: list[dict[str, Any]] = []
    revived: list[dict[str, Any]] = []
    for row in rows:
        target = str(row["target"])
        kind = str(row["kind"])
        raw_payload = row["payload"]
        payload = _json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
        if is_custom(target):
            # Its rights and record rules; everything else is in its definition.
            made = await applied_entities(connection, tenant_id=row["tenant_id"])
            entity_key = _resolve_entity(target, {BUILDER, *made})
        else:
            entity_key = _resolve_entity(target, active_entities)
        fields = set(fields_by_entity.get(entity_key or "", set()))
        for module in (KERNEL_NAME, *enabled.get(str(row["tenant_id"]), ())):
            fields |= patch_fields.get(module, {}).get(entity_key or "", set())
        reason = find_orphan_reason(
            kind=kind,
            target=target,
            payload=payload if isinstance(payload, Mapping) else None,
            entity_active=entity_key is not None,
            active_fields=fields,
            active_views=active_views,
        )
        problem: LocalizedText | None = None
        if reason is None and kind == "workflow" and entity_key is not None:
            try:
                problem = await _workflow_problem(
                    connection, tenant_id=row["tenant_id"], entity_key=entity_key
                )
            except errors.ValidationError as exc:
                # Another layer broke the whole entity: nothing on it works.
                problem = LocalizedText(str(exc))
            reason = str(problem) if problem is not None else None
        # Unknown kinds can never apply: the registry rejects them at write
        # time, so a stored one is an orphan by definition.
        if reason is None and kind not in CUSTOMIZATION_KINDS:
            reason = f"unknown customization kind {kind!r}"
        flagged = bool(row["is_orphaned"])
        entry = {
            "id": str(row["id"]),
            "tenant_id": str(row["tenant_id"]),
            "target": target,
            "kind": kind,
        }
        if reason is not None and not flagged:
            await update(
                connection,
                CUSTOMIZATION,
                row["id"],
                {
                    "is_orphaned": True,
                    "orphan_reason": reason,
                    "orphaned_at": Coalesce(NOW),
                    "updated_at": NOW,
                },
                tenant_id=row["tenant_id"],
            )
            orphaned.append({**entry, "reason": reason})
            if problem is not None and entity_key is not None:
                await emit_event(
                    connection,
                    tenant_id=row["tenant_id"],
                    event_type=WORKFLOW_INVALID_EVENT,
                    payload={"entity": entity_key, "reason": reason, "problem": asdict(problem)},
                    records=(),
                )
        elif reason is None and flagged:
            await update(
                connection,
                CUSTOMIZATION,
                row["id"],
                {
                    "is_orphaned": False,
                    "orphan_reason": None,
                    "orphaned_at": None,
                    "updated_at": NOW,
                },
                tenant_id=row["tenant_id"],
            )
            revived.append(entry)
    return {"orphaned": orphaned, "revived": revived}
