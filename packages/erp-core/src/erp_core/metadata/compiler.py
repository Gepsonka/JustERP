"""Compiled metadata for one tenant and entity (``ARCHITECTURE.md`` §7.5, §12).

v0 resolves three layers: base fields from ``meta.entity`` / ``meta.field``,
module patches from ``meta.patch`` (applied with the merged patch engine),
and the tenant's ``custom_field`` and ``naming_override`` customizations
from ``meta.customization``. Every other customization kind is ignored
for now. The result is one JSON
document per entity: properties, ordered fields, the form and list views,
and the metadata version the frontend needs to render the entity.

Caching is an in-process LRU keyed by
``(tenant_id, entity_key, metadata_version, customization_fingerprint)``.
The fingerprint covers the tenant's own customization rows because those
never bump the global metadata version; without it a tenant-side change
would keep serving the stale document. Entries are evicted by the
``meta_changed`` listener (:func:`start_meta_invalidation_listener`, coarse
v0 eviction of everything) and on next read after any customization write.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

import asyncpg
from pydantic import BaseModel, ConfigDict, Field

from erp_core import errors
from erp_core.db import EngineConnection, EngineSettings, EngineTransaction
from erp_core.metadata.patches import FIELD_TYPES, apply_entity_patch
from erp_core.naming import NamingRule, validate_naming_rule

__all__ = [
    "CompiledEntity",
    "CompiledField",
    "CompiledView",
    "compile_entity_document",
    "compute_etag",
    "customization_fingerprint",
    "get_compiled_entity",
    "invalidate_all_cached",
    "invalidate_cached_entity",
    "start_meta_invalidation_listener",
]

logger = logging.getLogger(__name__)

#: Customization kinds this compiler resolves (§8). Every other kind stored
#: in ``meta.customization`` is ignored for now (ticket: full compiler).
_CUSTOM_FIELD_KIND: Final = "custom_field"
_NAMING_OVERRIDE_KIND: Final = "naming_override"

#: Patch kind read from ``meta.patch`` for the entity layer (§10.1).
_ENTITY_PATCH_KIND: Final = "entity_patch"

#: Views every compiled document carries. Stored layouts win when present;
#: missing ones are synthesized from the field list so the frontend can
#: always render from this response alone.
_COMPILED_VIEW_TYPES: Final = ("form", "list")

_FIELD_NAME: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_NOTIFY_CHANNEL: Final = "meta_changed"

_CACHE_MAX_SIZE: Final = 512

type JsonValue = str | int | float | bool | list["JsonValue"] | dict[str, "JsonValue"] | None
"""JSON values stored in ``meta`` JSONB columns (options, layouts, payloads)."""


class CompiledField(BaseModel):
    """One resolved field: base, module-patched, or tenant custom field."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    label: str
    storage: str
    module: str
    required: bool = False
    read_only: bool = False
    unique: bool = False
    default: JsonValue = None
    options: dict[str, JsonValue] | None = None
    target: str | None = None
    depends_on: str | None = None
    permlevel: int = 0
    allow_on_submit: bool = False
    in_list_view: bool = False
    in_filter: bool = False


class CompiledView(BaseModel):
    """One resolved view layout, stored or synthesized (§7.4 element ids)."""

    model_config = ConfigDict(extra="forbid")

    key: str
    view_type: str
    layout: list[dict[str, JsonValue]]


class CompiledEntity(BaseModel):
    """The compiled document served by ``GET /api/v1/meta/{entity}`` (§7.5)."""

    model_config = ConfigDict(extra="forbid")

    key: str
    module: str
    table: str
    label: str
    is_child: bool = False
    is_submittable: bool = False
    naming: dict[str, JsonValue] | None = None
    title_field: str | None = None
    search_fields: list[str] = Field(default_factory=list)
    metadata_version: int
    fields: list[CompiledField] = Field(default_factory=list)
    views: dict[str, CompiledView] = Field(default_factory=dict)


def _coerce_json(value: Any) -> Any:
    """Parse a ``meta`` JSONB value, which arrives as text over asyncpg."""
    if isinstance(value, str):
        return json.loads(value)
    return value


def customization_fingerprint(customizations: Sequence[Mapping[str, Any]]) -> str:
    """Hash the tenant's customization rows for one entity.

    The global metadata version never moves on a tenant customization
    write, so the ETag and the cache key carry this fingerprint next to it.
    """
    canonical = json.dumps(
        [
            {
                "target": item.get("target"),
                "kind": item.get("kind"),
                "payload": _coerce_json(item.get("payload")),
                "updated_at": str(item.get("updated_at")),
            }
            for item in customizations
        ],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def compute_etag(*, version: int, fingerprint: str) -> str:
    """Strong ETag for a compiled document: global version + tenant state."""
    return f'"{version}:{fingerprint}"'


def _base_field_mappings(
    field_rows: Sequence[Mapping[str, Any]],
    definition_fields: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Base fields in patch-engine shape, with ``target`` restored from YAML.

    ``meta.field`` drops the link ``target`` (there is no column for it), so
    it is merged back from the entity ``definition`` JSON, which is the raw
    YAML (§7.3).
    """
    fields: list[dict[str, Any]] = []
    for row in field_rows:
        name = str(row["fieldname"])
        raw = definition_fields.get(name, {})
        merged: dict[str, Any] = {
            "name": name,
            "type": str(row["fieldtype"]),
            "label": str(row["label"]),
            "required": bool(row["required"]),
            "read_only": bool(row["read_only"]),
            "allow_on_submit": bool(raw.get("allow_on_submit", False))
            or bool(row.get("allow_on_submit", False)),
            "options": _coerce_json(row.get("options")) or {},
            "in_list_view": bool(row["in_list_view"]),
            "in_filter": bool(row["in_filter"]),
        }
        target = raw.get("target")
        if isinstance(target, str) and target:
            merged["target"] = target
        fields.append(merged)
    return fields


def _validate_custom_field(payload: Mapping[str, Any], *, source: str) -> dict[str, Any]:
    """Validate one ``custom_field`` payload into an ``add_fields`` entry.

    Custom fields live in ``custom`` JSONB (§6.5), so they are stored with
    ``storage: custom`` and owned by ``module: tenant``. Anything that is
    not a plain field definition is a 400: the admin UI must fix it, not
    silently drop it.
    """
    if not isinstance(payload, Mapping):
        raise errors.ValidationError(f"{source}: custom_field payload must be a mapping")
    name = payload.get("name")
    if not isinstance(name, str) or _FIELD_NAME.match(name) is None:
        raise errors.ValidationError(
            f"{source}: custom_field needs a valid field name, got {name!r}"
        )
    field_type = payload.get("type")
    if not isinstance(field_type, str) or field_type not in FIELD_TYPES:
        raise errors.ValidationError(
            f"{source}: custom_field {name!r} has unknown type {field_type!r}; "
            f"expected one of {sorted(FIELD_TYPES)}"
        )
    label = payload.get("label")
    if label is not None and (not isinstance(label, str) or not label):
        raise errors.ValidationError(
            f"{source}: custom_field {name!r} label must be a non-empty string"
        )
    options = payload.get("options", {})
    if not isinstance(options, Mapping):
        raise errors.ValidationError(f"{source}: custom_field {name!r} options must be a mapping")
    for flag in ("required", "read_only", "in_list_view", "in_filter"):
        if flag in payload and type(payload[flag]) is not bool:
            raise errors.ValidationError(
                f"{source}: custom_field {name!r} {flag!r} must be true or false"
            )
    definition: dict[str, Any] = {
        "name": name,
        "type": field_type,
        "label": label if isinstance(label, str) else name,
        "options": dict(options),
    }
    for key in ("required", "read_only", "in_list_view", "in_filter", "depends_on", "target"):
        if payload.get(key) is not None:
            definition[key] = payload[key]
    return definition


def _child_column_defs(
    field_rows: Sequence[Mapping[str, Any]],
    definition_fields: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, JsonValue]]:
    """Simplified column definitions for one child entity's rows.

    Shipped inside a parent ``table`` field's ``options.fields`` so the
    frontend can build row schemas without a second metadata fetch (§7.5,
    §17.2). Only base field rows are included (depth 1): a child's own
    ``table`` fields are not expanded further.
    """
    defs: list[dict[str, JsonValue]] = []
    for row in field_rows:
        name = str(row["fieldname"])
        raw = definition_fields.get(name, {})
        entry: dict[str, JsonValue] = {
            "name": name,
            "type": str(row["fieldtype"]),
            "label": str(row["label"]),
            "required": bool(row["required"]),
            "read_only": bool(row["read_only"]),
        }
        options = _coerce_json(row.get("options")) or {}
        if options:
            entry["options"] = options
        target = raw.get("target")
        if isinstance(target, str) and target:
            entry["target"] = target
        defs.append(entry)
    return defs


def _synthesized_form_layout(fields: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Default form layout: every field in one two-column section (§7.4)."""
    return [
        {
            "section": {"id": "sec_main", "columns": 2},
            "children": [
                {"field": {"id": f"f_{field['name']}", "field": field["name"]}} for field in fields
            ],
        }
    ]


def _synthesized_list_layout(fields: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Default list layout: ``in_list_view`` fields, or all fields as fallback."""
    listed = [field for field in fields if field.get("in_list_view")] or list(fields)
    return [
        {
            "table": {"id": "tbl_main"},
            "children": [
                {"field": {"id": f"f_{field['name']}", "field": field["name"]}} for field in listed
            ],
        }
    ]


def _layout_section(layout: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Deepest last section of a form layout, for custom-field injection (#13)."""
    found: dict[str, Any] | None = None
    for node in layout:
        if not isinstance(node, dict):
            continue
        if isinstance(node.get("section"), dict):
            found = node
        children = node.get("children")
        if isinstance(children, list):
            nested = _layout_section([item for item in children if isinstance(item, dict)])
            if nested is not None:
                found = nested
    return found


def _layout_table_children(layout: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Children of the first table node of a list layout (#13)."""
    for node in layout:
        if not isinstance(node, dict):
            continue
        if isinstance(node.get("table"), dict):
            children = node.get("children")
            return children if isinstance(children, list) else None
        children = node.get("children")
        if isinstance(children, list):
            nested = _layout_table_children([item for item in children if isinstance(item, dict)])
            if nested is not None:
                return nested
    return None


def _inject_custom_fields_into_stored_layouts(
    views: dict[str, CompiledView], adds: Sequence[Mapping[str, Any]]
) -> None:
    """Append tenant custom fields to stored form/list layouts (#13).

    Synthesized layouts already include every field; stored layouts predate
    the tenant's fields, so without this the new field would stay invisible
    in the form and list even though the compiled metadata carries it.
    Stored values never move: injection only adds layout nodes.
    """
    form = views.get("form")
    if form is not None:
        nodes: list[dict[str, JsonValue]] = [
            {"field": {"id": f"f_{item['name']}", "field": item["name"]}} for item in adds
        ]
        section = _layout_section(form.layout)
        if section is not None:
            children = section.get("children")
            if isinstance(children, list):
                children.extend(nodes)
            else:
                section["children"] = nodes
        else:
            form.layout.extend(nodes)
    listed = [item for item in adds if item.get("in_list_view")]
    table_view = views.get("list")
    if table_view is not None and listed:
        columns: list[dict[str, JsonValue]] = [
            {"column": {"id": f"c_{item['name']}", "field": item["name"]}} for item in listed
        ]
        children = _layout_table_children(table_view.layout)
        if children is not None:
            children.extend(columns)
        else:
            table_view.layout.extend(columns)


def compile_entity_document(
    *,
    entity: Mapping[str, Any],
    fields: Sequence[Mapping[str, Any]],
    entity_patches: Sequence[Mapping[str, Any]],
    customizations: Sequence[Mapping[str, Any]],
    views: Sequence[Mapping[str, Any]],
    version: int,
    child_columns: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> CompiledEntity:
    """Compile one entity from raw ``meta`` rows (pure: no I/O).

    ``entity_patches`` are ``meta.patch`` rows (``module`` + ``payload``);
    ``customizations`` are ``meta.customization`` rows, of which only
    ``custom_field`` and ``naming_override`` kinds apply here. Raises
    :class:`errors.NotFound` when the entity row is missing or inactive,
    and :class:`errors.ValidationError` for bad custom field payloads, an
    invalid naming series, or a ``{field}`` reference to an unknown field.
    """
    if not entity or not bool(entity.get("is_active", False)):
        raise errors.NotFound(f"Unknown entity {entity.get('key', '?')!r}")
    entity_key = str(entity["key"])

    definition = _coerce_json(entity.get("definition")) or {}
    raw_fields = definition.get("fields", []) if isinstance(definition, Mapping) else []
    definition_fields: dict[str, Mapping[str, Any]] = {
        str(item["name"]): item
        for item in raw_fields
        if isinstance(item, Mapping) and isinstance(item.get("name"), str)
    }

    working: dict[str, Any] = {
        "key": entity_key,
        "fields": _base_field_mappings(fields, definition_fields),
    }
    owners: dict[str, str] = {str(row["fieldname"]): str(row["module"]) for row in fields}
    storages: dict[str, str] = {
        str(row["fieldname"]): str(row.get("storage", "column")) for row in fields
    }
    for patch in entity_patches:
        module = str(patch.get("module", "?"))
        working = apply_entity_patch(
            working,
            _coerce_json(patch.get("payload")) or {},
            source=f"module:{module}",
        )
        payload = _coerce_json(patch.get("payload")) or {}
        added = payload.get("add_fields", []) if isinstance(payload, Mapping) else []
        for item in added:
            if isinstance(item, Mapping) and isinstance(item.get("name"), str):
                owners.setdefault(str(item["name"]), module)
                storages.setdefault(str(item["name"]), "column")

    tenant_adds: list[dict[str, Any]] = []
    for customization in customizations:
        if customization.get("kind") != _CUSTOM_FIELD_KIND:
            continue
        source = f"tenant customization {customization.get('id', '?')}"
        definition_entry = _validate_custom_field(
            _coerce_json(customization.get("payload")) or {}, source=source
        )
        if definition_entry["name"] in {field["name"] for field in working["fields"]}:
            raise errors.ValidationError(
                f"{source}: custom_field {definition_entry['name']!r} "
                f"already exists on {entity_key!r}"
            )
        tenant_adds.append(definition_entry)
    if tenant_adds:
        working = apply_entity_patch(
            working, {"add_fields": tenant_adds}, source=f"tenant:{entity_key}"
        )
        for item in tenant_adds:
            owners[item["name"]] = "tenant"
            storages[item["name"]] = "custom"

    if child_columns:
        enriched: list[Mapping[str, Any]] = []
        for item in working["fields"]:
            target = item.get("target")
            if item.get("type") == "table" and isinstance(target, str) and target in child_columns:
                options = dict(item.get("options") or {})
                options["fields"] = [dict(col) for col in child_columns[target]]
                item = {**item, "options": options}
            enriched.append(item)
        working["fields"] = enriched

    row_by_name: dict[str, Mapping[str, Any]] = {str(row["fieldname"]): row for row in fields}
    compiled_fields = [
        CompiledField(
            name=str(item["name"]),
            type=str(item["type"]),
            label=str(item.get("label") or item["name"]),
            storage=storages.get(str(item["name"]), "column"),
            module=owners.get(str(item["name"]), str(entity["module"])),
            required=bool(item.get("required", False)),
            read_only=bool(item.get("read_only", False)),
            unique=bool(row_by_name.get(str(item["name"]), {}).get("unique_field", False)),
            default=_coerce_json(row_by_name.get(str(item["name"]), {}).get("default_val")),
            options=_coerce_json(item.get("options")) or None,
            target=item.get("target") if isinstance(item.get("target"), str) else None,
            depends_on=row_by_name.get(str(item["name"]), {}).get("depends_on"),
            permlevel=int(row_by_name.get(str(item["name"]), {}).get("permlevel", 0)),
            allow_on_submit=bool(item.get("allow_on_submit", False)),
            in_list_view=bool(item.get("in_list_view", False)),
            in_filter=bool(item.get("in_filter", False)),
        )
        for item in working["fields"]
    ]

    stored_views = {
        str(view["view_type"]): CompiledView(
            key=str(view["key"]),
            view_type=str(view["view_type"]),
            layout=_coerce_json(view.get("layout")) or [],
        )
        for view in views
        if bool(view.get("is_active", True))
    }
    stored_kinds = set(stored_views)
    if "form" not in stored_views:
        stored_views["form"] = CompiledView(
            key=f"{entity_key}.form",
            view_type="form",
            layout=_synthesized_form_layout(working["fields"]),
        )
    if "list" not in stored_views:
        stored_views["list"] = CompiledView(
            key=f"{entity_key}.list",
            view_type="list",
            layout=_synthesized_list_layout(working["fields"]),
        )
    # Synthesized layouts already carry every field; stored layouts predate
    # the tenant's custom fields, so inject layout nodes for those views only.
    if tenant_adds and stored_kinds:
        _inject_custom_fields_into_stored_layouts(
            {kind: stored_views[kind] for kind in stored_kinds}, tenant_adds
        )

    field_names = {field.name for field in compiled_fields}
    naming = _compile_naming(
        entity.get("naming_rule"),
        customizations,
        entity_key=entity_key,
        field_names=field_names,
    )
    search_fields = entity.get("search_fields") or []
    return CompiledEntity(
        key=entity_key,
        module=str(entity["module"]),
        is_child=bool(entity.get("is_child", False)),
        table=str(entity["table_name"]),
        label=str(entity["label"]),
        is_submittable=bool(entity.get("is_submittable", False)),
        naming=naming if isinstance(naming, dict) else None,
        title_field=entity.get("title_field")
        if isinstance(entity.get("title_field"), str)
        else None,
        search_fields=[str(item) for item in search_fields],
        metadata_version=version,
        fields=compiled_fields,
        views=stored_views,
    )


type _CacheKey = tuple[str, str, int, str]
"""``(tenant_id, entity_key, metadata_version, customization_fingerprint)``."""

_cache: OrderedDict[_CacheKey, tuple[CompiledEntity, str]] = OrderedDict()
_cache_lock = threading.Lock()


def invalidate_cached_entity(*, tenant_id: str, entity_key: str) -> int:
    """Evict every cached document for one tenant and entity; returns evicted count."""
    with _cache_lock:
        doomed = [key for key in _cache if key[0] == tenant_id and key[1] == entity_key]
        for key in doomed:
            del _cache[key]
        return len(doomed)


def invalidate_all_cached() -> int:
    """Evict the whole compiled cache (v0 ``meta_changed`` handling)."""
    with _cache_lock:
        evicted = len(_cache)
        _cache.clear()
        return evicted


def _check_series_fields(rule: NamingRule, *, source: str, field_names: set[str]) -> None:
    """Reject ``{field}`` references to fields the entity does not have."""
    for name in rule.pattern.field_names:
        if name not in field_names:
            raise errors.ValidationError(
                f"{source}: unknown field {name!r} in naming series "
                f"{rule.series!r}; the series may only reference the entity's own fields"
            )


def _compile_naming(
    raw: Any,
    customizations: Sequence[Mapping[str, Any]],
    *,
    entity_key: str,
    field_names: set[str],
) -> dict[str, Any] | None:
    """Resolve the compiled ``naming`` rule: base series plus the tenant's
    ``naming_override`` customization, if any (§8 layer 3, issue #27).

    The base ``naming_rule`` and the override payload are validated like
    any series, and every ``{field}`` reference must name a field of this
    entity — otherwise ``metadata compile --check`` fails with a clear
    error. The latest ``naming_override`` row for the target wins and
    replaces the base rule outright (``gap_free`` defaults to ``False``).
    """
    base: NamingRule | None = None
    if raw is not None:
        base = validate_naming_rule(_coerce_json(raw), source=f"entity {entity_key!r} naming")
        _check_series_fields(base, source=f"entity {entity_key!r} naming", field_names=field_names)
    override_rule: NamingRule | None = None
    override_id: Any = None
    for customization in customizations:
        if customization.get("kind") != _NAMING_OVERRIDE_KIND:
            continue
        override_id = customization.get("id", "?")
        override_rule = validate_naming_rule(
            _coerce_json(customization.get("payload")),
            source=f"tenant customization {override_id} (naming_override)",
        )
    if override_rule is not None:
        _check_series_fields(
            override_rule,
            source=f"tenant customization {override_id} (naming_override)",
            field_names=field_names,
        )
    effective = override_rule if override_rule is not None else base
    if effective is None:
        return None
    return {"series": effective.series, "gap_free": effective.gap_free}


def _row_dict(row: asyncpg.Record) -> dict[str, Any]:
    # Iterating a Record yields values; keys() gives the column names.
    return {key: row[key] for key in row.keys()}  # noqa: SIM118


async def _fetch_version(connection: EngineConnection) -> int:
    value = await connection.fetchval("select version from meta.metadata_version where id = 1")
    return int(value or 0)


def _table_targets(definition: Mapping[str, Any]) -> set[str]:
    """Child entity keys referenced by ``table`` fields in raw YAML shape."""
    targets: set[str] = set()
    raw_fields = definition.get("fields", []) if isinstance(definition, Mapping) else []
    for item in raw_fields if isinstance(raw_fields, list) else []:
        if (
            isinstance(item, Mapping)
            and item.get("type") == "table"
            and isinstance(item.get("target"), str)
            and item["target"]
        ):
            targets.add(str(item["target"]))
    return targets


async def _fetch_child_columns(
    connection: EngineConnection,
    *,
    entity: Mapping[str, Any],
    entity_patches: Sequence[Mapping[str, Any]],
    customizations: Sequence[Mapping[str, Any]],
) -> dict[str, list[dict[str, JsonValue]]]:
    """Load simplified row columns for every ``table`` target of one entity.

    Targets are collected from the base definition, module patches and
    tenant custom fields, then resolved in two catalog queries. Unknown or
    inactive child entities are skipped: the write path reports them as an
    integration error instead of serving a schema-less table.
    """
    targets = _table_targets(_coerce_json(entity.get("definition")) or {})
    for patch in entity_patches:
        payload = _coerce_json(patch.get("payload")) or {}
        if isinstance(payload, Mapping):
            added = payload.get("add_fields", [])
            targets |= _table_targets({"fields": added} if isinstance(added, list) else {})
    for customization in customizations:
        if customization.get("kind") != _CUSTOM_FIELD_KIND:
            continue
        payload = _coerce_json(customization.get("payload")) or {}
        if isinstance(payload, Mapping) and payload.get("type") == "table":
            target = payload.get("target")
            if isinstance(target, str) and target:
                targets.add(target)
    if not targets:
        return {}
    child_entities = {
        str(row["key"]): _coerce_json(row.get("definition")) or {}
        for row in await connection.fetch(
            "select key, definition from meta.entity where key = any($1) and is_active",
            sorted(targets),
        )
    }
    if not child_entities:
        return {}
    rows_by_entity: dict[str, list[dict[str, Any]]] = {key: [] for key in child_entities}
    for row in await connection.fetch(
        "select entity_key, fieldname, fieldtype, label, required, read_only, options"
        " from meta.field where entity_key = any($1) and is_active"
        " order by created_at, fieldname",
        sorted(child_entities),
    ):
        rows_by_entity.setdefault(str(row["entity_key"]), []).append(_row_dict(row))
    columns: dict[str, list[dict[str, JsonValue]]] = {}
    for key, definition in child_entities.items():
        raw_fields = definition.get("fields", []) if isinstance(definition, Mapping) else []
        definition_fields: dict[str, Mapping[str, Any]] = {
            str(item["name"]): item
            for item in raw_fields
            if isinstance(item, Mapping) and isinstance(item.get("name"), str)
        }
        columns[key] = _child_column_defs(rows_by_entity.get(key, []), definition_fields)
    return columns


async def get_compiled_entity(
    tx: EngineTransaction, *, tenant_id: UUID, entity_key: str
) -> tuple[CompiledEntity, str]:
    """Compile (or reuse the cached) document for one tenant and entity.

    The tenant's customization rows are read first: their fingerprint joins
    the global metadata version in the cache key and the ETag, so a tenant
    customization write is visible on the next read even though it never
    bumps the version. Raises :class:`errors.NotFound` for unknown entities.
    """
    connection = tx.connection
    version = await _fetch_version(connection)
    customization_rows = [
        _row_dict(row)
        for row in await connection.fetch(
            "select id, target, kind, payload, updated_at from meta.customization"
            " where target = $1 order by created_at",
            entity_key,
        )
    ]
    fingerprint = customization_fingerprint(customization_rows)
    cache_key: _CacheKey = (str(tenant_id), entity_key, version, fingerprint)
    with _cache_lock:
        if cache_key in _cache:
            _cache.move_to_end(cache_key)
            return _cache[cache_key]

    entity_row = await connection.fetchrow(
        "select key, module, table_name, label, is_child, is_submittable, naming_rule,"
        " title_field, search_fields, track_changes, definition, is_active"
        " from meta.entity where key = $1",
        entity_key,
    )
    if entity_row is None:
        raise errors.NotFound(f"Unknown entity {entity_key!r}")
    field_rows = [
        _row_dict(row)
        for row in await connection.fetch(
            "select entity_key, fieldname, module, fieldtype, label, storage, options,"
            " required, read_only, unique_field, default_val, depends_on, permlevel,"
            " allow_on_submit, in_list_view, in_filter from meta.field"
            " where entity_key = $1 and is_active order by created_at, fieldname",
            entity_key,
        )
    ]
    patch_rows = [
        _row_dict(row)
        for row in await connection.fetch(
            "select module, payload from meta.patch"
            " where target = $1 and kind = $2 and is_active order by created_at",
            entity_key,
            _ENTITY_PATCH_KIND,
        )
    ]
    view_rows = [
        _row_dict(row)
        for row in await connection.fetch(
            "select key, entity_key, view_type, module, layout, is_active from meta.view"
            " where entity_key = $1 and is_active order by created_at",
            entity_key,
        )
    ]

    child_columns = await _fetch_child_columns(
        connection,
        entity=_row_dict(entity_row),
        entity_patches=patch_rows,
        customizations=customization_rows,
    )
    document = compile_entity_document(
        entity=_row_dict(entity_row),
        fields=field_rows,
        entity_patches=patch_rows,
        customizations=customization_rows,
        views=view_rows,
        version=version,
        child_columns=child_columns,
    )
    etag = compute_etag(version=version, fingerprint=fingerprint)
    with _cache_lock:
        _cache[cache_key] = (document, etag)
        _cache.move_to_end(cache_key)
        while len(_cache) > _CACHE_MAX_SIZE:
            _cache.popitem(last=False)
    return document, etag


def _handle_notification(connection: object, pid: int, channel: str, payload: str) -> None:
    del connection, pid, channel, payload  # v0 evicts coarsely; the payload is unused.
    evicted = invalidate_all_cached()
    logger.info("meta_changed received; evicted %d compiled document(s)", evicted)


async def _serve_listener(connection: asyncpg.Connection) -> None:
    await connection.add_listener(_NOTIFY_CHANNEL, _handle_notification)
    logger.info("listening for %s to evict compiled metadata", _NOTIFY_CHANNEL)
    try:
        await asyncio.Future()
    finally:
        try:
            await connection.remove_listener(_NOTIFY_CHANNEL, _handle_notification)
        finally:
            await connection.close()


async def start_meta_invalidation_listener(
    *, database_url: str | None = None
) -> asyncio.Task[None] | None:
    """Start the ``meta_changed`` listener that evicts the compiled cache.

    Returns the background task, or ``None`` when no database is reachable
    (tests, offline work): compilation keeps working, it just never gets
    push eviction. The caller owns the task and must cancel it on shutdown.
    """
    url = database_url
    if url is None:
        url = EngineSettings().database_url.get_secret_value()
    try:
        connection = await asyncpg.connect(url, timeout=5)
    except Exception:
        logger.warning(
            "compiled metadata cache: no database for %s listener; running without eviction",
            _NOTIFY_CHANNEL,
            exc_info=True,
        )
        return None
    return asyncio.create_task(_serve_listener(connection), name="meta-changed-listener")
