"""Sync module YAML metadata into the meta.* catalog (ARCHITECTURE.md §9.5).

Module YAML under ``modules/<name>/metadata/{entities,views}/*.yaml`` is the
authoring format, alongside ``metadata/permissions.yaml`` and the optional
``metadata/record_rules.yaml``; the ``meta`` tables are the database copy
the engine reads.
:func:`sync_module_metadata` loads the YAML, validates entities against
``schemas/entity.schema.json`` (permissions and record rules against
``schemas/permissions.schema.json`` / ``schemas/record_rules.schema.json``;
views get structural checks — no view schema
exists yet), and upserts everything in one transaction. Rows the YAML no
longer declares are flagged inactive, never deleted, so tenant
customizations that target them can be reported as orphaned instead of
silently lost (§8). The metadata version is bumped — and ``meta_changed``
notified — only when a row actually changes, so a repeat install is a
silent no-op.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import asyncpg
import yaml
from jsonschema.validators import validator_for

from erp_core.data.checked import CheckedConnection
from erp_core.data.publish import publishing_transaction
from erp_core.data.writes import (
    NOW,
    Excluded,
    In,
    Increment,
    InRows,
    Table,
    insert_many,
    update,
    update_where,
    upsert,
)
from erp_core.errors import ValidationError
from erp_core.kernel.audit import audit_table
from erp_core.kernel.catalog_hooks import reload_catalog_hooks
from erp_core.kernel.meta_changed import publish_meta_changed
from erp_core.metadata.indexes import (
    ensure_field_index,
    field_needs_index,
    has_link_index,
    release_field_index,
)
from erp_core.naming import is_fixed_series, validate_naming_rule
from erp_core.permissions import RIGHTS

_VALID_MODULE = re.compile(r"^[a-z][a-z0-9_]*$")
_VIEW_TYPES = frozenset({"form", "list", "kanban", "calendar", "report"})

#: ``meta.permission`` right flags, in :data:`RIGHTS` order.
_PERMISSION_FLAGS: Final = tuple(f"can_{right}" for right in RIGHTS)

# The global metadata tables this sync writes (no tenant column).
ENTITY: Final = Table(
    "meta.entity",
    columns=(
        "module",
        "table_name",
        "label",
        "is_child",
        "is_submittable",
        "is_singleton",
        "naming_rule",
        "title_field",
        "search_fields",
        "track_changes",
        "definition",
        "is_active",
        "updated_at",
    ),
    key=("key",),
    tenant_column=None,
)
FIELD: Final = Table(
    "meta.field",
    columns=(
        "module",
        "fieldtype",
        "label",
        "storage",
        "options",
        "required",
        "read_only",
        "unique_field",
        "default_val",
        "depends_on",
        "permlevel",
        "allow_on_submit",
        "personal_data",
        "in_list_view",
        "in_filter",
        "is_active",
        "updated_at",
    ),
    key=("entity_key", "fieldname"),
    tenant_column=None,
)
VIEW: Final = Table(
    "meta.view",
    columns=("entity_key", "view_type", "module", "layout", "is_active", "updated_at"),
    key=("key",),
    tenant_column=None,
)
WORKFLOW: Final = Table(
    "meta.workflow",
    columns=("module", "name", "definition", "is_active", "updated_at"),
    key=("entity_key",),
    tenant_column=None,
)
PERMISSION: Final = Table(
    "meta.permission",
    columns=(
        "entity_key",
        "role",
        "permlevel",
        "module",
        "if_owner",
        *_PERMISSION_FLAGS,
        "is_active",
        "updated_at",
    ),
    tenant_column=None,
)
RECORD_RULE: Final = Table(
    "meta.record_rule",
    columns=("entity_key", "module", "roles", "apply_to", "filter", "is_active", "updated_at"),
    tenant_column=None,
)
INSTALLED_MODULE: Final = Table(
    "meta.installed_module",
    columns=("version", "state", "updated_at"),
    key=("name",),
    tenant_column=None,
)
#: Module patches (§10.1). Written by tests and tools; the compiler reads them.
PATCH: Final = Table(
    "meta.patch", columns=("module", "target", "kind", "payload", "created_at"), tenant_column=None
)
#: The singleton catalogue version (row ``id = 1``), part of the compiled cache key.
METADATA_VERSION: Final = Table(
    "meta.metadata_version", columns=("version", "updated_at"), tenant_column=None
)


class MetadataError(Exception):
    """Base error for metadata loading and sync failures."""


class MetadataValidationError(MetadataError):
    """Raised when module YAML fails schema or structural validation."""


@dataclass(frozen=True, slots=True)
class EntityRow:
    """Normalized entity ready for meta.entity (JSON columns as text)."""

    key: str
    module: str
    table_name: str
    label: str
    is_child: bool
    is_submittable: bool
    is_singleton: bool
    naming_rule: str | None
    title_field: str | None
    search_fields: list[str] | None
    track_changes: bool
    definition: str


@dataclass(frozen=True, slots=True)
class FieldRow:
    """Normalized field ready for meta.field (JSON columns as text)."""

    entity_key: str
    fieldname: str
    module: str
    fieldtype: str
    label: str
    storage: str
    options: str | None
    required: bool
    read_only: bool
    unique_field: bool
    default_val: str | None
    depends_on: str | None
    permlevel: int
    allow_on_submit: bool
    personal_data: bool
    in_list_view: bool
    in_filter: bool


@dataclass(frozen=True, slots=True)
class ViewRow:
    """Normalized view ready for meta.view (layout as normalized JSON text)."""

    key: str
    entity_key: str
    view_type: str
    module: str
    layout: str


@dataclass(frozen=True, slots=True)
class PermissionRow:
    """Normalized role grant ready for meta.permission."""

    entity_key: str
    role: str
    permlevel: int
    module: str
    can_read: bool
    can_write: bool
    can_create: bool
    can_delete: bool
    can_submit: bool
    can_cancel: bool
    can_amend: bool
    can_email: bool
    can_report: bool
    can_import: bool
    can_export: bool
    can_print: bool
    can_share: bool
    can_set_user_permissions: bool
    if_owner: bool


@dataclass(frozen=True, slots=True)
class RecordRuleRow:
    """Normalized record rule ready for meta.record_rule (filter as JSON text)."""

    entity_key: str
    module: str
    roles: tuple[str, ...]
    apply_to: tuple[str, ...]
    filter_json: str


@dataclass(frozen=True, slots=True)
class WorkflowRow:
    """Normalized workflow ready for meta.workflow (definition as JSON text)."""

    entity_key: str
    module: str
    name: str
    definition: str


@dataclass(frozen=True, slots=True)
class ModuleMetadata:
    """Pure load result: everything a module declares, before any SQL."""

    module: str
    version: str
    entities: tuple[EntityRow, ...]
    fields: tuple[FieldRow, ...]
    views: tuple[ViewRow, ...]
    workflows: tuple[WorkflowRow, ...] = ()
    permissions: tuple[PermissionRow, ...] = ()
    record_rules: tuple[RecordRuleRow, ...] = ()


@dataclass(frozen=True, slots=True)
class SyncResult:
    """Outcome of one sync; changed is False when the install was a no-op."""

    module: str
    changed: bool
    version: int
    entities: int
    fields: int
    views: int
    deactivated_entities: int
    deactivated_fields: int
    deactivated_views: int
    workflows: int = 0
    deactivated_workflows: int = 0
    permissions: int = 0
    record_rules: int = 0
    deactivated_permissions: int = 0
    deactivated_record_rules: int = 0


def _default_repo_root() -> Path:
    # .../packages/erp-core/src/erp_core/metadata/sync.py -> repo root.
    return Path(__file__).resolve().parents[5]


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise MetadataValidationError(f"{path}: invalid YAML ({exc})") from exc
    if not isinstance(raw, dict):
        raise MetadataValidationError(f"{path}: expected a mapping at the top level")
    return raw


def _require_text(data: dict[str, Any], field_name: str, source: str) -> str:
    value = data.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise MetadataValidationError(f"{source}: {field_name!r} must be a non-empty string")
    return value


def _normalize_json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _load_schema(repo_root: Path, name: str) -> dict[str, Any]:
    schema_path = repo_root / "schemas" / name
    try:
        schema = json.loads(schema_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise MetadataError(f"cannot load schema {schema_path}: {exc}") from exc
    if not isinstance(schema, dict):
        raise MetadataError(f"schema {schema_path} must contain an object")
    return schema


def _entity_schema(repo_root: Path) -> dict[str, Any]:
    return _load_schema(repo_root, "entity.schema.json")


def _validate_with_schema(data: dict[str, Any], schema: dict[str, Any], source: str) -> None:
    validator = validator_for(schema)(schema)
    errors = sorted(validator.iter_errors(data), key=lambda error: list(error.path))
    if errors:
        first = errors[0]
        location = "/".join(str(p) for p in first.path) or "<root>"
        raise MetadataValidationError(f"{source}: {location}: {first.message}")


def _validate_entity(data: dict[str, Any], schema: dict[str, Any], source: str) -> None:
    _validate_with_schema(data, schema, source)
    for required in ("entity", "module", "table", "label"):
        _require_text(data, required, source)
    singleton = bool(data.get("singleton", False))
    if singleton and bool(data.get("is_child", False)):
        raise MetadataValidationError(f"{source}: 'singleton' entities cannot be child entities")
    if data.get("naming") is not None:
        if singleton:
            _validate_fixed_naming(data["naming"], source)
        else:
            try:
                validate_naming_rule(data["naming"], source=f"{source}: 'naming'")
            except ValidationError as exc:
                raise MetadataValidationError(str(exc)) from exc
    fields = data.get("fields", [])
    if not isinstance(fields, list):
        raise MetadataValidationError(f"{source}: 'fields' must be a list")
    for index, item in enumerate(fields):
        if not isinstance(item, dict):
            raise MetadataValidationError(f"{source}: fields[{index}] must be a mapping")
        for required in ("name", "type"):
            value = item.get(required)
            if not isinstance(value, str) or not value.strip():
                raise MetadataValidationError(
                    f"{source}: fields[{index}].{required!r} must be a non-empty string"
                )
        if item.get("type") == "table":
            target = item.get("target")
            if not isinstance(target, str) or not target.strip():
                raise MetadataValidationError(
                    f"{source}: fields[{index}] type 'table' needs a 'target'"
                    " child entity (e.g. 'sales.SalesOrderItem')"
                )
            storage = item.get("storage", "virtual")
            if storage != "virtual":
                raise MetadataValidationError(
                    f"{source}: fields[{index}] type 'table' stores its rows in the"
                    " child table, so 'storage' must be 'virtual'"
                )
    if data.get("ledger") is not None:
        _validate_ledger(data["ledger"], fields, data, source)
    if data.get("tree") is not None:
        _validate_tree(data["tree"], fields, data, source)


#: Depth cap applied when a tree block omits ``max_depth`` (issue #263).
_TREE_DEFAULT_MAX_DEPTH: Final = 32

#: Hard cap on a tree entity's depth (matches ``apply_tree_standards``).
_TREE_MAX_DEPTH_LIMIT: Final = 1000


def _validate_tree(tree: Any, fields: list[Any], data: Mapping[str, Any], source: str) -> None:
    """Validate the ``tree`` block of one entity (issue #263, ARCHITECTURE.md §7).

    The parent must name a stored ``link`` column field whose target is
    the entity itself; a tree is never a child table or a singleton
    (child rows carry their own parent linkage, a singleton row has no
    siblings to order). The kernel's tree rule
    (:mod:`erp_core.kernel.document_guards`) enforces the rest
    (tenant-local parents, no cycles, depth) at write time.
    """
    entity_name = data.get("entity", "?")
    entity_key = f"{data.get('module', '?')}.{entity_name}"
    if not isinstance(tree, dict):
        raise MetadataValidationError(f"{source}: 'tree' must be a mapping")
    unknown = sorted(set(tree) - {"parent", "max_depth"})
    if unknown:
        raise MetadataValidationError(f"{source}: unknown tree option(s): {', '.join(unknown)}")
    for lifecycle in ("is_child", "singleton"):
        if bool(data.get(lifecycle, False)):
            raise MetadataValidationError(
                f"{source}: entity {entity_name!r} declares 'tree' and"
                f" {lifecycle!r}: hierarchical data needs one row per node"
            )
    by_name: dict[str, Any] = {
        item["name"]: item
        for item in fields
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    parent = tree.get("parent")
    if not isinstance(parent, str) or not parent.strip():
        raise MetadataValidationError(f"{source}: 'tree.parent' must be a non-empty field name")
    field = by_name.get(parent)
    if field is None:
        raise MetadataValidationError(
            f"{source}: tree parent {parent!r} is not a field of entity {entity_name!r}"
        )
    if field.get("type") != "link" or field.get("storage", "column") != "column":
        raise MetadataValidationError(
            f"{source}: tree parent {parent!r} must be a stored link"
            " (column) field to the entity itself"
        )
    if field.get("target") != entity_key:
        raise MetadataValidationError(
            f"{source}: tree parent {parent!r} must link to the entity"
            f" itself ({entity_key!r}), got {field.get('target')!r}"
        )
    max_depth = tree.get("max_depth", _TREE_DEFAULT_MAX_DEPTH)
    if (
        isinstance(max_depth, bool)
        or not isinstance(max_depth, int)
        or not 1 <= max_depth <= _TREE_MAX_DEPTH_LIMIT
    ):
        raise MetadataValidationError(
            f"{source}: 'tree.max_depth' must be an integer 1..{_TREE_MAX_DEPTH_LIMIT}"
        )


#: Columns the posting service manages on every ledger table (generated from
#: the ``ledger`` block): entity metadata must not declare fields under these names.
_LEDGER_RESERVED_FIELDS: Final = frozenset(
    {"source_entity", "source_id", "reversal_of", "is_reversal"}
)

#: Field types a ledger amount may sum: the balance cache stores numerics.
_LEDGER_AMOUNT_TYPES: Final = frozenset({"int", "decimal", "currency", "percent", "quantity"})

#: Field types that can never be a ledger dimension (no stored column).
_LEDGER_NON_DIMENSION_TYPES: Final = frozenset({"table", "computed"})


def _validate_ledger(ledger: Any, fields: list[Any], data: Mapping[str, Any], source: str) -> None:
    """Validate the ``ledger`` block of one entity (issue #46, ARCHITECTURE.md §20).

    Dimensions and amounts must name declared column fields (amounts must
    be numeric); a field cannot serve as both; the service-managed link
    columns are reserved; and a ledger is never submittable, a singleton,
    or a child table (ledger rows are inserted by ``post_entries`` and
    carry no docstatus lifecycle of their own).
    """
    entity_name = data.get("entity", "?")
    if not isinstance(ledger, dict):
        raise MetadataValidationError(f"{source}: 'ledger' must be a mapping")
    unknown = sorted(set(ledger) - {"dimensions", "amounts", "allow_negative"})
    if unknown:
        raise MetadataValidationError(f"{source}: unknown ledger option(s): {', '.join(unknown)}")
    for lifecycle in ("submittable", "singleton", "is_child"):
        if bool(data.get(lifecycle, False)):
            raise MetadataValidationError(
                f"{source}: entity {entity_name!r} declares 'ledger' and"
                f" {lifecycle!r}: ledger rows are append-only entries written"
                " by the posting service, never lifecycle documents"
            )
    by_name: dict[str, Any] = {
        item["name"]: item
        for item in fields
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    reserved = sorted(set(by_name) & _LEDGER_RESERVED_FIELDS)
    if reserved:
        raise MetadataValidationError(
            f"{source}: field(s) {', '.join(reserved)} are reserved for the"
            " ledger posting links (source_entity, source_id, reversal_of,"
            " is_reversal) and cannot be declared on a ledger entity"
        )
    personal = sorted(
        str(item["name"])
        for item in fields
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and bool(item.get("personal_data", False))
    )
    if personal:
        raise MetadataValidationError(
            f"{source}: field(s) {', '.join(personal)} of ledger entity"
            f" {entity_name!r} are flagged personal_data: the anonymization"
            " trigger exception never opens ledger fields, so a flagged"
            " ledger field could never be anonymized -- unflag it or move"
            " the personal value to a non-ledger entity"
        )
    dimensions = ledger.get("dimensions")
    amounts = ledger.get("amounts")
    for key, value in (("dimensions", dimensions), ("amounts", amounts)):
        if not isinstance(value, list) or not value:
            raise MetadataValidationError(
                f"{source}: 'ledger.{key}' must be a non-empty list of field names"
            )
        for name in value:
            if not isinstance(name, str) or not name.strip():
                raise MetadataValidationError(
                    f"{source}: 'ledger.{key}' must be a non-empty list of field names"
                )
        duplicates = sorted({name for name in value if value.count(name) > 1})
        if duplicates:
            raise MetadataValidationError(
                f"{source}: 'ledger.{key}' lists {', '.join(duplicates)} more than once"
            )
    assert isinstance(dimensions, list)
    assert isinstance(amounts, list)
    overlap = sorted(set(dimensions) & set(amounts))
    if overlap:
        raise MetadataValidationError(
            f"{source}: field(s) {', '.join(overlap)} cannot be both a"
            " ledger dimension and a ledger amount"
        )
    for name in dimensions:
        field = by_name.get(name)
        if field is None:
            raise MetadataValidationError(
                f"{source}: ledger dimension {name!r} is not a field of entity {entity_name!r}"
            )
        if (
            field.get("type") in _LEDGER_NON_DIMENSION_TYPES
            or field.get("storage", "column") != "column"
        ):
            raise MetadataValidationError(
                f"{source}: ledger dimension {name!r} must be a stored column"
                " field (no table, computed, or custom/virtual field)"
            )
    for name in amounts:
        field = by_name.get(name)
        if field is None:
            raise MetadataValidationError(
                f"{source}: ledger amount {name!r} is not a field of entity {entity_name!r}"
            )
        if (
            field.get("type") not in _LEDGER_AMOUNT_TYPES
            or field.get("storage", "column") != "column"
        ):
            raise MetadataValidationError(
                f"{source}: ledger amount {name!r} must be a numeric column"
                f" field (one of {sorted(_LEDGER_AMOUNT_TYPES)})"
            )
    allow_negative = ledger.get("allow_negative", False)
    if type(allow_negative) is not bool:
        raise MetadataValidationError(f"{source}: 'ledger.allow_negative' must be true or false")


def _validate_fixed_naming(naming: Any, source: str) -> None:
    """Validate the naming block of a singleton entity (issue #37).

    A singleton document keeps one fixed name per tenant, so its series
    must be fixed (literal text only: no counter, date part or ``{field}``
    reference). Counter series are rejected here instead of in
    :func:`validate_naming_rule`, which mandates exactly one counter run.
    """
    if not isinstance(naming, dict):
        raise MetadataValidationError(f"{source}: 'naming' must be a mapping")
    series = naming.get("series")
    if not isinstance(series, str) or not series.strip():
        raise MetadataValidationError(f"{source}: 'naming.series' must be a non-empty string")
    gap_free = naming.get("gap_free", False)
    if not isinstance(gap_free, bool):
        raise MetadataValidationError(f"{source}: 'naming.gap_free' must be true or false")
    unknown = sorted(set(naming) - {"series", "gap_free"})
    if unknown:
        raise MetadataValidationError(f"{source}: unknown naming option(s): {', '.join(unknown)}")
    if not is_fixed_series(series):
        raise MetadataValidationError(
            f"{source}: 'singleton' entities must use a fixed naming series"
            f" (literal text only, no counter, date part or field reference): {series!r}"
        )


def _normalize_entity(module: str, data: dict[str, Any]) -> EntityRow:
    name = _require_text(data, "entity", module)
    declared_module = _require_text(data, "module", name)
    if declared_module != module:
        raise MetadataValidationError(
            f"entity {name!r}: module {declared_module!r} does not match "
            f"directory module {module!r}"
        )
    search_fields = data.get("search_fields")
    if search_fields is not None and (
        not isinstance(search_fields, list)
        or not all(isinstance(item, str) for item in search_fields)
    ):
        raise MetadataValidationError(f"entity {name!r}: 'search_fields' must be a list of strings")
    definition = _normalize_json(data)
    assert definition is not None  # data is never None; keeps mypy strict
    return EntityRow(
        key=f"{module}.{name}",
        module=module,
        table_name=_require_text(data, "table", name),
        label=_require_text(data, "label", name),
        is_child=bool(data.get("is_child", False)),
        is_submittable=bool(data.get("submittable", False)),
        is_singleton=bool(data.get("singleton", False)),
        naming_rule=_normalize_json(data.get("naming")),
        title_field=data.get("title_field") if isinstance(data.get("title_field"), str) else None,
        search_fields=search_fields,
        track_changes=bool(data.get("track_changes", True)),
        definition=definition,
    )


def _normalize_field(entity_key: str, module: str, item: dict[str, Any]) -> FieldRow:
    raw_name = item.get("name")
    assert isinstance(raw_name, str)  # validated by _validate_entity
    raw_type = item.get("type")
    assert isinstance(raw_type, str)  # validated by _validate_entity
    label = item.get("label")
    return FieldRow(
        entity_key=entity_key,
        fieldname=raw_name,
        module=str(item.get("module", module)),
        fieldtype=raw_type,
        label=label if isinstance(label, str) and label.strip() else raw_name,
        storage=str(item.get("storage", "column")),
        options=_normalize_json(item.get("options")),
        required=bool(item.get("required", False)),
        read_only=bool(item.get("read_only", False)),
        unique_field=bool(item.get("unique", item.get("unique_field", False))),
        default_val=_normalize_json(item.get("default", item.get("default_val"))),
        depends_on=item.get("depends_on") if isinstance(item.get("depends_on"), str) else None,
        permlevel=int(item.get("permlevel", 0)),
        allow_on_submit=bool(item.get("allow_on_submit", False)),
        personal_data=bool(item.get("personal_data", False)),
        in_list_view=bool(item.get("in_list_view", False)),
        in_filter=bool(item.get("in_filter", False)),
    )


def _normalize_view(module: str, data: dict[str, Any], source: str) -> ViewRow:
    name = _require_text(data, "view", source)
    entity_ref = _require_text(data, "entity", source)
    if "." not in entity_ref:
        entity_ref = f"{module}.{entity_ref}"
    view_type = _require_text(data, "type", source)
    if view_type not in _VIEW_TYPES:
        raise MetadataValidationError(
            f"{source}: type {view_type!r} must be one of {sorted(_VIEW_TYPES)}"
        )
    layout = data.get("layout", [])
    if not isinstance(layout, list):
        raise MetadataValidationError(f"{source}: 'layout' must be a list")
    normalized_layout = _normalize_json(layout)
    assert normalized_layout is not None
    return ViewRow(
        key=f"{module}.{name}",
        entity_key=entity_ref,
        view_type=view_type,
        module=module,
        layout=normalized_layout,
    )


def _normalize_workflow(
    module: str,
    data: dict[str, Any],
    source: str,
    submittable: Mapping[str, bool],
    repo_root: Path,
) -> WorkflowRow:
    """Validate one workflow file against the schema plus the semantic rules.

    ``submittable`` says for each of the module's entities whether it is.
    """
    from erp_core.metadata.workflows import normalize_workflow, require_submitted_state

    _validate_with_schema(data, _load_schema(repo_root, "workflow.schema.json"), source)
    entity_ref = data.get("entity")
    if not isinstance(entity_ref, str) or not entity_ref.strip():
        raise MetadataValidationError(f"{source}: 'entity' must be a non-empty string")
    entity_key = entity_ref if "." in entity_ref else f"{module}.{entity_ref}"
    if entity_key not in submittable:
        raise MetadataValidationError(
            f"workflow {data.get('workflow', '?')!r}: unknown entity {entity_key!r}"
        )
    try:
        normalized = normalize_workflow({**data, "entity": entity_key}, source=source)
        if submittable[entity_key]:
            require_submitted_state(normalized, source=source)
    except ValidationError as exc:
        raise MetadataValidationError(str(exc)) from exc
    definition = _normalize_json(normalized)
    assert definition is not None
    return WorkflowRow(
        entity_key=entity_key,
        module=module,
        name=str(normalized["workflow"]),
        definition=definition,
    )


def _normalize_permission(
    module: str, item: dict[str, Any], source: str, entity_keys: set[str]
) -> PermissionRow:
    entity_ref = item.get("entity")
    if not isinstance(entity_ref, str) or not entity_ref.strip():
        raise MetadataValidationError(f"{source}: permission 'entity' must be a non-empty string")
    entity_key = entity_ref if "." in entity_ref else f"{module}.{entity_ref}"
    if entity_key not in entity_keys:
        raise MetadataValidationError(f"{source}: permission for unknown entity {entity_key!r}")
    role = item.get("role")
    if not isinstance(role, str) or not role.strip():
        raise MetadataValidationError(f"{source}: permission 'role' must be a non-empty string")
    permlevel = item.get("permlevel", 0)
    if isinstance(permlevel, bool) or not isinstance(permlevel, int) or permlevel < 0:
        raise MetadataValidationError(f"{source}: permission permlevel must be an integer >= 0")
    flags: dict[str, bool] = {}
    for right in RIGHTS:
        value = item.get(right, False)
        if type(value) is not bool:
            raise MetadataValidationError(f"{source}: permission {right!r} must be true or false")
        flags[right] = value
    if_owner = item.get("if_owner", False)
    if type(if_owner) is not bool:
        raise MetadataValidationError(f"{source}: permission if_owner must be true or false")
    return PermissionRow(
        entity_key=entity_key,
        role=role,
        permlevel=permlevel,
        module=module,
        can_read=flags["read"],
        can_write=flags["write"],
        can_create=flags["create"],
        can_delete=flags["delete"],
        can_submit=flags["submit"],
        can_cancel=flags["cancel"],
        can_amend=flags["amend"],
        can_email=flags["email"],
        can_report=flags["report"],
        can_import=flags["import"],
        can_export=flags["export"],
        can_print=flags["print"],
        can_share=flags["share"],
        can_set_user_permissions=flags["set_user_permissions"],
        if_owner=if_owner,
    )


def _normalize_record_rule(
    module: str, item: dict[str, Any], source: str, entity_keys: set[str]
) -> RecordRuleRow:
    entity_ref = item.get("entity")
    if not isinstance(entity_ref, str) or not entity_ref.strip():
        raise MetadataValidationError(f"{source}: record rule 'entity' must be a non-empty string")
    entity_key = entity_ref if "." in entity_ref else f"{module}.{entity_ref}"
    if entity_key not in entity_keys:
        raise MetadataValidationError(f"{source}: record rule for unknown entity {entity_key!r}")
    roles = item.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(entry, str) for entry in roles):
        raise MetadataValidationError(f"{source}: record rule roles must be a list of strings")
    apply_to = item.get("apply_to", ["read", "write"])
    if (
        not isinstance(apply_to, list)
        or not apply_to
        or not all(isinstance(entry, str) and entry in RIGHTS for entry in apply_to)
    ):
        raise MetadataValidationError(
            f"{source}: record rule apply_to must list rights from {sorted(RIGHTS)}"
        )
    rule_filter = item.get("filter")
    if not isinstance(rule_filter, dict) or not rule_filter:
        raise MetadataValidationError(f"{source}: record rule needs a non-empty 'filter' mapping")
    return RecordRuleRow(
        entity_key=entity_key,
        module=module,
        roles=tuple(sorted(roles)),
        apply_to=tuple(sorted(apply_to)),
        filter_json=json.dumps(rule_filter, sort_keys=True, separators=(",", ":")),
    )


def _load_permission_rows(
    module: str,
    module_dir: Path,
    entity_keys: set[str],
    kinds: tuple[tuple[str, str, str], ...],
    *,
    repo_root: Path | None = None,
) -> tuple[list[PermissionRow], list[RecordRuleRow]]:
    """Load ``permissions.yaml`` + ``record_rules.yaml`` (issue #26).

    ``kinds`` holds ``(filename, schema name, top-level key)`` triples.
    Missing files mean no grants (default deny); present files must
    validate and reference entities this module declares.
    """
    permissions: list[PermissionRow] = []
    record_rules: list[RecordRuleRow] = []
    # ``module_dir.parents[1]`` is the repo root for ``modules/<name>/``
    # checkouts; kernel callers pass ``repo_root`` explicitly.
    root = repo_root if repo_root is not None else module_dir.parents[1]
    for filename, schema_name, top_key in kinds:
        path = module_dir / "metadata" / filename
        if not path.is_file():
            continue
        data = _read_yaml(path)
        _validate_with_schema(data, _load_schema(root, schema_name), str(path))
        items = data.get(top_key, [])
        assert isinstance(items, list)
        for index, item in enumerate(items):
            assert isinstance(item, dict)
            source = f"{path}#{top_key}[{index}]"
            if filename == "permissions.yaml":
                permissions.append(_normalize_permission(module, item, source, entity_keys))
            else:
                record_rules.append(_normalize_record_rule(module, item, source, entity_keys))
    return permissions, record_rules


def load_module_metadata(module: str, repo_root: Path | None = None) -> ModuleMetadata:
    """Load and validate a module's entities and views without touching the DB."""
    if not _VALID_MODULE.match(module):
        raise MetadataError(f"invalid module name: {module!r}")
    root = repo_root if repo_root is not None else _default_repo_root()
    module_dir = root / "modules" / module
    if not module_dir.is_dir():
        raise MetadataError(f"no such module: {module_dir}")
    manifest = _read_yaml(module_dir / "module.yaml")
    version = manifest.get("version", "0.0.0")
    if not isinstance(version, str) or not version.strip():
        raise MetadataValidationError(f"{module_dir}/module.yaml: 'version' must be a string")

    schema = _entity_schema(root)
    entities: list[EntityRow] = []
    fields: list[FieldRow] = []
    entities_dir = module_dir / "metadata" / "entities"
    if entities_dir.is_dir():
        for path in sorted(entities_dir.glob("*.yaml")):
            data = _read_yaml(path)
            _validate_entity(data, schema, str(path))
            entity = _normalize_entity(module, data)
            entities.append(entity)
            raw_fields = data.get("fields", [])
            assert isinstance(raw_fields, list)
            for item in raw_fields:
                assert isinstance(item, dict)
                fields.append(_normalize_field(entity.key, module, item))

    views: list[ViewRow] = []
    views_dir = module_dir / "metadata" / "views"
    if views_dir.is_dir():
        for path in sorted(views_dir.glob("*.yaml")):
            views.append(_normalize_view(module, _read_yaml(path), str(path)))

    entity_keys = {entity.key for entity in entities}
    for view in views:
        if view.entity_key not in entity_keys:
            raise MetadataValidationError(f"view {view.key!r}: unknown entity {view.entity_key!r}")
    workflows: list[WorkflowRow] = []
    workflows_dir = module_dir / "metadata" / "workflows"
    if workflows_dir.is_dir():
        for path in sorted(workflows_dir.glob("*.yaml")):
            workflows.append(
                _normalize_workflow(
                    module,
                    _read_yaml(path),
                    str(path),
                    {entity.key: entity.is_submittable for entity in entities},
                    root,
                )
            )
    permission_rows, record_rule_rows = _load_permission_rows(
        module,
        module_dir,
        entity_keys,
        (
            ("permissions.yaml", "permissions.schema.json", "permissions"),
            ("record_rules.yaml", "record_rules.schema.json", "record_rules"),
        ),
    )
    return ModuleMetadata(
        module=module,
        version=version,
        entities=tuple(entities),
        fields=tuple(fields),
        views=tuple(views),
        workflows=tuple(workflows),
        permissions=tuple(permission_rows),
        record_rules=tuple(record_rule_rows),
    )


def _db_json(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise MetadataError(f"stored JSON is corrupt: {exc}") from exc
    return json.dumps(parsed, sort_keys=True, separators=(",", ":"))


async def _current_version(conn: asyncpg.Connection) -> int:
    return int(await conn.fetchval("select version from meta.metadata_version where id = 1") or 0)


async def bump_metadata_version(conn: Any) -> int:
    """Advance the catalogue version by one and return it (issue #361).

    Was the ``meta.bump_metadata_version()`` SQL function. The update locks
    the singleton row, so concurrent syncs bump one after the other.
    """
    row = await update(conn, METADATA_VERSION, 1, {"version": Increment(1), "updated_at": NOW})
    if row is None:
        raise MetadataError("meta.metadata_version has no row: run the platform migrations")
    return int(row["version"])


async def _sync_permissions(
    conn: asyncpg.Connection, metadata: ModuleMetadata
) -> tuple[int, int, bool]:
    """Upsert this module's permission grants (issue #26).

    Returns ``(active count, deactivated count, changed)``. Grants the YAML
    no longer declares are flagged inactive, never deleted.
    """
    existing = {
        (
            record["entity_key"],
            record["role"],
            int(record["permlevel"]),
            bool(record["if_owner"]),
        ): record
        for record in await conn.fetch(
            "select id, entity_key, role, permlevel, if_owner, can_read, can_write,"
            " can_create, can_delete, can_submit, can_cancel, can_amend, can_email,"
            " can_report, can_import, can_export, can_print, can_share,"
            " can_set_user_permissions,"
            " is_active from meta.permission where module = $1",
            metadata.module,
        )
    }
    changed = False
    desired = {
        (row.entity_key, row.role, row.permlevel, row.if_owner): row for row in metadata.permissions
    }
    inserts: list[dict[str, Any]] = []
    for key, row in desired.items():
        record = existing.get(key)
        flags = (
            row.can_read,
            row.can_write,
            row.can_create,
            row.can_delete,
            row.can_submit,
            row.can_cancel,
            row.can_amend,
            row.can_email,
            row.can_report,
            row.can_import,
            row.can_export,
            row.can_print,
            row.can_share,
            row.can_set_user_permissions,
        )
        flag_values = dict(zip(_PERMISSION_FLAGS, flags, strict=True))
        if record is None:
            inserts.append(
                {
                    "entity_key": row.entity_key,
                    "role": row.role,
                    "permlevel": row.permlevel,
                    "module": row.module,
                    **flag_values,
                    "if_owner": row.if_owner,
                    "is_active": True,
                }
            )
        else:
            same = (
                bool(record["can_read"]) == row.can_read
                and bool(record["can_write"]) == row.can_write
                and bool(record["can_create"]) == row.can_create
                and bool(record["can_delete"]) == row.can_delete
                and bool(record["can_submit"]) == row.can_submit
                and bool(record["can_cancel"]) == row.can_cancel
                and bool(record["can_amend"]) == row.can_amend
                and bool(record["can_email"]) == row.can_email
                and bool(record["can_report"]) == row.can_report
                and bool(record["can_import"]) == row.can_import
                and bool(record["can_export"]) == row.can_export
                and bool(record["can_print"]) == row.can_print
                and bool(record["can_share"]) == row.can_share
                and bool(record["can_set_user_permissions"]) == row.can_set_user_permissions
                and bool(record["is_active"])
            )
            if not same:
                await update(
                    conn,
                    PERMISSION,
                    record["id"],
                    {**flag_values, "is_active": True, "updated_at": NOW},
                )
                changed = True
    if inserts:
        await insert_many(conn, PERMISSION, inserts)
        changed = True
    deactivate_ids = [
        record["id"]
        for key, record in existing.items()
        if key not in desired and bool(record["is_active"])
    ]
    if deactivate_ids:
        await update_where(
            conn, PERMISSION, {"is_active": False, "updated_at": NOW}, {"id": In(deactivate_ids)}
        )
        changed = True
    return len(desired), len(deactivate_ids), changed


async def _sync_record_rules(
    conn: asyncpg.Connection, metadata: ModuleMetadata
) -> tuple[int, int, bool]:
    """Upsert this module's record rules (issue #26).

    Rules have no stable YAML key, so desired rows match existing ones on
    the full row ``(entity, roles, apply_to, filter)``; anything the YAML
    no longer declares is flagged inactive, never deleted. Returns
    ``(active count, deactivated count, changed)``.
    """
    existing = await conn.fetch(
        "select id, entity_key, roles, apply_to, filter, is_active"
        " from meta.record_rule where module = $1",
        metadata.module,
    )
    changed = False
    matched_ids: set[UUID] = set()
    inserts: list[dict[str, Any]] = []
    reactivate_ids: list[UUID] = []
    for row in metadata.record_rules:
        match = None
        for record in existing:
            if (
                record["entity_key"] == row.entity_key
                and sorted(record["roles"] or []) == list(row.roles)
                and sorted(record["apply_to"] or []) == list(row.apply_to)
                and _db_json(record["filter"]) == row.filter_json
            ):
                match = record
                break
        if match is None:
            inserts.append(
                {
                    "entity_key": row.entity_key,
                    "module": row.module,
                    "roles": list(row.roles),
                    "apply_to": list(row.apply_to),
                    "filter": row.filter_json,
                    "is_active": True,
                }
            )
        else:
            matched_ids.add(match["id"])
            if not bool(match["is_active"]) and match["id"] not in reactivate_ids:
                reactivate_ids.append(match["id"])
    if inserts:
        await insert_many(conn, RECORD_RULE, inserts)
        changed = True
    if reactivate_ids:
        await update_where(
            conn, RECORD_RULE, {"is_active": True, "updated_at": NOW}, {"id": In(reactivate_ids)}
        )
        changed = True
    deactivate_ids = [
        record["id"]
        for record in existing
        if record["id"] not in matched_ids and bool(record["is_active"])
    ]
    if deactivate_ids:
        await update_where(
            conn, RECORD_RULE, {"is_active": False, "updated_at": NOW}, {"id": In(deactivate_ids)}
        )
        changed = True
    return len(metadata.record_rules), len(deactivate_ids), changed


async def _sync_field_indexes(
    conn: asyncpg.Connection,
    metadata: ModuleMetadata,
    existing_fields: dict[tuple[str, str], Any],
    deactivated_fields: list[tuple[str, str]],
) -> None:
    """Reconcile per-field access-path indexes (issue #173, ADR 0006).

    For every active column field flagged ``in_list_view``/``in_filter`` (or
    named in the entity's ``search_fields``) with a sortable type, ensure
    the ``(tenant_id, column, id)`` index exists; module migrations run
    before the sync, so the columns are present. For freshly deactivated
    column fields that used to be indexed, drop the engine-managed index. A
    link whose foreign key has the same index in the migrations gets none here.
    Both helpers are idempotent and validate identifiers server-side.
    """
    tables = {entity.key: entity.table_name.split(".") for entity in metadata.entities}
    searches = {entity.key: set(entity.search_fields or ()) for entity in metadata.entities}
    for item in metadata.fields:
        location = tables.get(item.entity_key)
        if location is None or len(location) != 2:
            continue
        if field_needs_index(
            storage=item.storage,
            fieldtype=item.fieldtype,
            in_list_view=item.in_list_view,
            in_filter=item.in_filter,
            in_search=item.fieldname in searches.get(item.entity_key, set()),
        ):
            await ensure_field_index(conn, location[0], location[1], item.fieldname)
    for entity_key, fieldname in deactivated_fields:
        record = existing_fields.get((entity_key, fieldname))
        if record is None or record["storage"] != "column":
            continue
        location = tables.get(entity_key)
        if location is None or len(location) != 2:
            continue
        if field_needs_index(
            storage=str(record["storage"]),
            fieldtype=str(record["fieldtype"]),
            in_list_view=bool(record["in_list_view"]),
            in_filter=bool(record["in_filter"]),
            in_search=False,
        ):
            await release_field_index(conn, location[0], location[1], fieldname)


def _desired_tree(definition: str | None) -> tuple[str, int] | None:
    """Parse the ``tree`` block of a stored entity definition (issue #263).

    Returns ``(parent, max_depth)`` or ``None`` when the entity declares no
    tree. Stored definitions passed sync validation, so a malformed block
    here is a programmer error and fails fast instead of wiring a broken
    trigger.
    """
    if not definition:
        return None
    try:
        data = json.loads(definition)
    except (ValueError, TypeError):
        raise MetadataError(f"entity definition is not JSON: {definition!r}") from None
    if not isinstance(data, dict):
        return None
    tree = data.get("tree")
    if tree is None:
        return None
    if not isinstance(tree, dict) or not isinstance(tree.get("parent"), str):
        raise MetadataError(f"entity definition has an invalid tree block: {tree!r}")
    max_depth = tree.get("max_depth", _TREE_DEFAULT_MAX_DEPTH)
    if (
        isinstance(max_depth, bool)
        or not isinstance(max_depth, int)
        or not 1 <= max_depth <= _TREE_MAX_DEPTH_LIMIT
    ):
        raise MetadataError(f"entity definition has an invalid tree.max_depth: {max_depth!r}")
    return tree["parent"], max_depth


async def _sync_tree_standards(
    conn: asyncpg.Connection,
    metadata: ModuleMetadata,
    existing_entities: dict[str, Any],
) -> None:
    """Wire ``core.apply_tree_standards`` for entities declaring ``tree`` (#263).

    The engine's DDL path for tree entities: after module migrations add
    the parent column, the sync installs the ``(tenant_id, parent)`` index
    unless the parent's foreign key brought one (or drops it when an entity
    stops declaring ``tree``); the tree rule
    itself is a kernel write hook, reloaded from the catalog after the
    sync. Helpers are idempotent and validate
    identifiers server-side. Tables that do not exist yet (metadata-only
    sync callers) are skipped: the next sync with the table present
    wires them.
    """
    for entity in metadata.entities:
        location = entity.table_name.split(".")
        if len(location) != 2:
            continue
        schema, table = location
        desired = _desired_tree(entity.definition)
        record = existing_entities.get(entity.key)
        previous = _desired_tree(record["definition"] if record is not None else None)
        if desired is None:
            if previous is not None:
                await conn.execute("select core.drop_tree_standards($1, $2)", schema, table)
            continue
        if desired == previous:
            continue
        exists = await conn.fetchval("select to_regclass($1)", f"{schema}.{table}")
        if exists is None:
            continue
        parent, max_depth = desired
        if await has_link_index(conn, schema, table, parent):
            continue  # the parent link's foreign key already has the access path
        await conn.execute(
            "select core.apply_tree_standards($1, $2, $3, $4)",
            schema,
            table,
            parent,
            max_depth,
        )
    desired_keys = {entity.key for entity in metadata.entities}
    for key, record in existing_entities.items():
        if key in desired_keys or _desired_tree(record["definition"]) is None:
            continue
        location = str(record["table_name"]).split(".")
        if len(location) != 2:
            continue
        await conn.execute("select core.drop_tree_standards($1, $2)", location[0], location[1])


async def _sync_in_transaction(
    conn: asyncpg.Connection, metadata: ModuleMetadata, *, update_installed: bool = True
) -> SyncResult:
    # Entity tables are audited (erp_core.kernel.audit): a module synced at
    # runtime is audited in this process from now on.
    for entity in metadata.entities:
        audit_table(entity.table_name)
    existing_entities = {
        record["key"]: record
        for record in await conn.fetch(
            "select key, module, table_name, label, is_child, is_submittable,"
            " is_singleton, naming_rule, title_field, search_fields, track_changes,"
            " definition, is_active from meta.entity where module = $1",
            metadata.module,
        )
    }
    existing_fields = {
        (record["entity_key"], record["fieldname"]): record
        for record in await conn.fetch(
            "select entity_key, fieldname, module, fieldtype, label, storage, options,"
            " required, read_only, unique_field, default_val, depends_on, permlevel,"
            " allow_on_submit, personal_data, in_list_view, in_filter, is_active"
            " from meta.field where module = $1",
            metadata.module,
        )
    }
    existing_views = {
        record["key"]: record
        for record in await conn.fetch(
            "select key, entity_key, view_type, module, layout, is_active"
            " from meta.view where module = $1",
            metadata.module,
        )
    }
    existing_workflows = {
        record["entity_key"]: record
        for record in await conn.fetch(
            "select entity_key, module, name, definition, is_active"
            " from meta.workflow where module = $1",
            metadata.module,
        )
    }

    changed = False

    desired_entities = {entity.key: entity for entity in metadata.entities}
    new_entities: list[dict[str, Any]] = []
    for entity in metadata.entities:
        record = existing_entities.get(entity.key)
        values = {
            "table_name": entity.table_name,
            "label": entity.label,
            "is_child": entity.is_child,
            "is_submittable": entity.is_submittable,
            "is_singleton": entity.is_singleton,
            "naming_rule": entity.naming_rule,
            "title_field": entity.title_field,
            "search_fields": entity.search_fields,
            "track_changes": entity.track_changes,
            "definition": entity.definition,
            "is_active": True,
        }
        if record is None:
            new_entities.append({"key": entity.key, "module": entity.module, **values})
        else:
            same = (
                record["table_name"] == entity.table_name
                and record["label"] == entity.label
                and bool(record["is_child"]) == entity.is_child
                and bool(record["is_submittable"]) == entity.is_submittable
                and bool(record["is_singleton"]) == entity.is_singleton
                and _db_json(record["naming_rule"]) == entity.naming_rule
                and record["title_field"] == entity.title_field
                and (None if record["search_fields"] is None else list(record["search_fields"]))
                == entity.search_fields
                and bool(record["track_changes"]) == entity.track_changes
                and _db_json(record["definition"]) == entity.definition
                and bool(record["is_active"])
            )
            if not same:
                await update(conn, ENTITY, entity.key, {**values, "updated_at": NOW})
                changed = True
    if new_entities:
        await insert_many(conn, ENTITY, new_entities)
        changed = True
    deactivated_entities = [
        key
        for key, record in existing_entities.items()
        if key not in desired_entities and bool(record["is_active"])
    ]
    if deactivated_entities:
        await update_where(
            conn, ENTITY, {"is_active": False, "updated_at": NOW}, {"key": In(deactivated_entities)}
        )
        changed = True

    desired_fields = {(item.entity_key, item.fieldname): item for item in metadata.fields}
    new_fields: list[dict[str, Any]] = []
    for item in metadata.fields:
        record = existing_fields.get((item.entity_key, item.fieldname))
        field_values = {
            "module": item.module,
            "fieldtype": item.fieldtype,
            "label": item.label,
            "storage": item.storage,
            "options": item.options,
            "required": item.required,
            "read_only": item.read_only,
            "unique_field": item.unique_field,
            "default_val": item.default_val,
            "depends_on": item.depends_on,
            "permlevel": item.permlevel,
            "allow_on_submit": item.allow_on_submit,
            "personal_data": item.personal_data,
            "in_list_view": item.in_list_view,
            "in_filter": item.in_filter,
            "is_active": True,
        }
        if record is None:
            new_fields.append(
                {"entity_key": item.entity_key, "fieldname": item.fieldname, **field_values}
            )
        else:
            same = (
                record["module"] == item.module
                and record["fieldtype"] == item.fieldtype
                and record["label"] == item.label
                and record["storage"] == item.storage
                and _db_json(record["options"]) == item.options
                and bool(record["required"]) == item.required
                and bool(record["read_only"]) == item.read_only
                and bool(record["unique_field"]) == item.unique_field
                and _db_json(record["default_val"]) == item.default_val
                and record["depends_on"] == item.depends_on
                and int(record["permlevel"]) == item.permlevel
                and bool(record["allow_on_submit"]) == item.allow_on_submit
                and bool(record["personal_data"]) == item.personal_data
                and bool(record["in_list_view"]) == item.in_list_view
                and bool(record["in_filter"]) == item.in_filter
                and bool(record["is_active"])
            )
            if not same:
                await update(
                    conn,
                    FIELD,
                    (item.entity_key, item.fieldname),
                    {**field_values, "updated_at": NOW},
                )
                changed = True
    if new_fields:
        await insert_many(conn, FIELD, new_fields)
        changed = True
    deactivated_fields = [
        key
        for key, record in existing_fields.items()
        if key not in desired_fields and bool(record["is_active"])
    ]
    if deactivated_fields:
        await update_where(
            conn,
            FIELD,
            {"is_active": False, "updated_at": NOW},
            {("entity_key", "fieldname"): InRows(deactivated_fields)},
        )
        changed = True

    await _sync_field_indexes(conn, metadata, existing_fields, deactivated_fields)
    await _sync_tree_standards(conn, metadata, existing_entities)

    desired_views = {view.key: view for view in metadata.views}
    new_views: list[dict[str, Any]] = []
    for view in metadata.views:
        record = existing_views.get(view.key)
        view_values = {
            "entity_key": view.entity_key,
            "view_type": view.view_type,
            "layout": view.layout,
            "is_active": True,
        }
        if record is None:
            new_views.append({"key": view.key, "module": view.module, **view_values})
        else:
            same = (
                record["entity_key"] == view.entity_key
                and record["view_type"] == view.view_type
                and _db_json(record["layout"]) == view.layout
                and bool(record["is_active"])
            )
            if not same:
                await update(conn, VIEW, view.key, {**view_values, "updated_at": NOW})
                changed = True
    if new_views:
        await insert_many(conn, VIEW, new_views)
        changed = True
    deactivated_views = [
        key
        for key, record in existing_views.items()
        if key not in desired_views and bool(record["is_active"])
    ]
    if deactivated_views:
        await update_where(
            conn, VIEW, {"is_active": False, "updated_at": NOW}, {"key": In(deactivated_views)}
        )
        changed = True

    desired_workflows = {wflow.entity_key: wflow for wflow in metadata.workflows}
    deactivated_workflows: list[str] = []
    new_workflows: list[dict[str, Any]] = []
    for wflow in metadata.workflows:
        record = existing_workflows.get(wflow.entity_key)
        workflow_values = {
            "module": wflow.module,
            "name": wflow.name,
            "definition": wflow.definition,
            "is_active": True,
        }
        if record is None:
            new_workflows.append({"entity_key": wflow.entity_key, **workflow_values})
        else:
            same = (
                record["module"] == wflow.module
                and record["name"] == wflow.name
                and _db_json(record["definition"]) == wflow.definition
                and bool(record["is_active"])
            )
            if not same:
                await update(
                    conn,
                    WORKFLOW,
                    wflow.entity_key,
                    {**workflow_values, "updated_at": NOW},
                )
                changed = True
    if new_workflows:
        await insert_many(conn, WORKFLOW, new_workflows)
        changed = True
    deactivated_workflows = [
        key
        for key, record in existing_workflows.items()
        if key not in desired_workflows and bool(record["is_active"])
    ]
    if deactivated_workflows:
        await update_where(
            conn,
            WORKFLOW,
            {"is_active": False, "updated_at": NOW},
            {"entity_key": In(deactivated_workflows)},
        )
        changed = True

    permission_count, deactivated_permissions, permissions_changed = await _sync_permissions(
        conn, metadata
    )
    changed = changed or permissions_changed
    record_rule_count, deactivated_record_rules, record_rules_changed = await _sync_record_rules(
        conn, metadata
    )
    changed = changed or record_rules_changed

    installed = None
    if update_installed:
        installed = await conn.fetchrow(
            "select version, state from meta.installed_module where name = $1", metadata.module
        )
    if update_installed and (
        installed is None
        or installed["version"] != metadata.version
        or installed["state"] != "installed"
    ):
        await upsert(
            conn,
            INSTALLED_MODULE,
            {"name": metadata.module, "version": metadata.version, "state": "installed"},
            conflict=["name"],
            update={"version": Excluded(), "state": Excluded(), "updated_at": NOW},
        )
        changed = True

    if changed:
        version = await bump_metadata_version(conn)
        # The catalogue writes above published their own scoped
        # ``meta_changed``; this one names the module (evicts everything).
        await publish_meta_changed(conn, module=metadata.module)
    else:
        version = await _current_version(conn)
    if changed:
        # The catalog moved: this process writes the new entity tables
        # with their document rules from here on (other processes reload
        # on the meta_changed notification).
        await reload_catalog_hooks(conn)
    return SyncResult(
        module=metadata.module,
        changed=changed,
        version=version,
        entities=len(metadata.entities),
        fields=len(metadata.fields),
        views=len(metadata.views),
        workflows=len(metadata.workflows),
        deactivated_entities=len(deactivated_entities),
        deactivated_fields=len(deactivated_fields),
        deactivated_views=len(deactivated_views),
        deactivated_workflows=len(deactivated_workflows),
        permissions=permission_count,
        record_rules=record_rule_count,
        deactivated_permissions=deactivated_permissions,
        deactivated_record_rules=deactivated_record_rules,
    )


async def sync_module_metadata(
    module: str,
    *,
    database_url: str | None = None,
    conn: asyncpg.Connection | None = None,
    repo_root: Path | None = None,
) -> SyncResult:
    """Upsert a module's YAML into meta.* in one transaction (ARCH §9.5).

    Takes either an open ``conn`` (used as-is, sync runs its own
    transaction on it) or a ``database_url``/``DATABASE_URL`` to connect
    with. Returns what was synced; ``changed`` is False on a repeat run.
    """
    metadata = load_module_metadata(module, repo_root)
    if conn is not None:
        async with publishing_transaction(conn):
            return await _sync_in_transaction(conn, metadata)
    url = database_url or os.environ.get("DATABASE_URL", "")
    if not url:
        raise MetadataError("set DATABASE_URL or pass database_url / conn")
    owned = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        async with publishing_transaction(owned):
            return await _sync_in_transaction(owned, metadata)
    finally:
        await owned.close()
