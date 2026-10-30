"""Sync module YAML metadata into the meta.* catalog (ARCHITECTURE.md §9.5).

Module YAML under ``modules/<name>/metadata/{entities,views}/*.yaml`` is the
authoring format; the ``meta`` tables are the database copy the engine reads.
:func:`sync_module_metadata` loads the YAML, validates entities against
``schemas/entity.schema.json`` (views get structural checks — no view schema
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import yaml
from jsonschema.validators import validator_for

_VALID_MODULE = re.compile(r"^[a-z][a-z0-9_]*$")
_VIEW_TYPES = frozenset({"form", "list", "kanban", "calendar", "report"})
_NOTIFY_CHANNEL = "meta_changed"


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
class ModuleMetadata:
    """Pure load result: everything a module declares, before any SQL."""

    module: str
    version: str
    entities: tuple[EntityRow, ...]
    fields: tuple[FieldRow, ...]
    views: tuple[ViewRow, ...]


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


def _entity_schema(repo_root: Path) -> dict[str, Any]:
    schema_path = repo_root / "schemas" / "entity.schema.json"
    try:
        schema = json.loads(schema_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise MetadataError(f"cannot load entity schema {schema_path}: {exc}") from exc
    if not isinstance(schema, dict):
        raise MetadataError(f"entity schema {schema_path} must contain an object")
    return schema


def _validate_entity(data: dict[str, Any], schema: dict[str, Any], source: str) -> None:
    validator = validator_for(schema)(schema)
    errors = sorted(validator.iter_errors(data), key=lambda error: list(error.path))
    if errors:
        first = errors[0]
        location = "/".join(str(p) for p in first.path) or "<root>"
        raise MetadataValidationError(f"{source}: {location}: {first.message}")
    for required in ("entity", "module", "table", "label"):
        _require_text(data, required, source)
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
    return ModuleMetadata(
        module=module,
        version=version,
        entities=tuple(entities),
        fields=tuple(fields),
        views=tuple(views),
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


async def _sync_in_transaction(conn: asyncpg.Connection, metadata: ModuleMetadata) -> SyncResult:
    existing_entities = {
        record["key"]: record
        for record in await conn.fetch(
            "select key, module, table_name, label, is_child, is_submittable,"
            " naming_rule, title_field, search_fields, track_changes, definition,"
            " is_active from meta.entity where module = $1",
            metadata.module,
        )
    }
    existing_fields = {
        (record["entity_key"], record["fieldname"]): record
        for record in await conn.fetch(
            "select entity_key, fieldname, module, fieldtype, label, storage, options,"
            " required, read_only, unique_field, default_val, depends_on, permlevel,"
            " in_list_view, in_filter, is_active from meta.field where module = $1",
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

    changed = False

    desired_entities = {entity.key: entity for entity in metadata.entities}
    for entity in metadata.entities:
        record = existing_entities.get(entity.key)
        if record is None:
            await conn.execute(
                "insert into meta.entity (key, module, table_name, label, is_child,"
                " is_submittable, naming_rule, title_field, search_fields,"
                " track_changes, definition, is_active)"
                " values ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11::jsonb, true)",
                entity.key,
                entity.module,
                entity.table_name,
                entity.label,
                entity.is_child,
                entity.is_submittable,
                entity.naming_rule,
                entity.title_field,
                entity.search_fields,
                entity.track_changes,
                entity.definition,
            )
            changed = True
        else:
            same = (
                record["table_name"] == entity.table_name
                and record["label"] == entity.label
                and bool(record["is_child"]) == entity.is_child
                and bool(record["is_submittable"]) == entity.is_submittable
                and _db_json(record["naming_rule"]) == entity.naming_rule
                and record["title_field"] == entity.title_field
                and (list(record["search_fields"]) if record["search_fields"] else None)
                == entity.search_fields
                and bool(record["track_changes"]) == entity.track_changes
                and _db_json(record["definition"]) == entity.definition
                and bool(record["is_active"])
            )
            if not same:
                await conn.execute(
                    "update meta.entity set table_name = $2, label = $3, is_child = $4,"
                    " is_submittable = $5, naming_rule = $6::jsonb, title_field = $7,"
                    " search_fields = $8, track_changes = $9, definition = $10::jsonb,"
                    " is_active = true, updated_at = now() where key = $1",
                    entity.key,
                    entity.table_name,
                    entity.label,
                    entity.is_child,
                    entity.is_submittable,
                    entity.naming_rule,
                    entity.title_field,
                    entity.search_fields,
                    entity.track_changes,
                    entity.definition,
                )
                changed = True
    deactivated_entities = [
        key
        for key, record in existing_entities.items()
        if key not in desired_entities and bool(record["is_active"])
    ]
    if deactivated_entities:
        await conn.execute(
            "update meta.entity set is_active = false, updated_at = now()"
            " where key = any($1::text[])",
            deactivated_entities,
        )
        changed = True

    desired_fields = {(item.entity_key, item.fieldname): item for item in metadata.fields}
    for item in metadata.fields:
        record = existing_fields.get((item.entity_key, item.fieldname))
        if record is None:
            await conn.execute(
                "insert into meta.field (entity_key, fieldname, module, fieldtype, label,"
                " storage, options, required, read_only, unique_field, default_val,"
                " depends_on, permlevel, in_list_view, in_filter, is_active)"
                " values ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11::jsonb,"
                " $12, $13, $14, $15, true)",
                item.entity_key,
                item.fieldname,
                item.module,
                item.fieldtype,
                item.label,
                item.storage,
                item.options,
                item.required,
                item.read_only,
                item.unique_field,
                item.default_val,
                item.depends_on,
                item.permlevel,
                item.in_list_view,
                item.in_filter,
            )
            changed = True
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
                and bool(record["in_list_view"]) == item.in_list_view
                and bool(record["in_filter"]) == item.in_filter
                and bool(record["is_active"])
            )
            if not same:
                await conn.execute(
                    "update meta.field set module = $3, fieldtype = $4, label = $5,"
                    " storage = $6, options = $7::jsonb, required = $8, read_only = $9,"
                    " unique_field = $10, default_val = $11::jsonb, depends_on = $12,"
                    " permlevel = $13, in_list_view = $14, in_filter = $15,"
                    " is_active = true, updated_at = now()"
                    " where entity_key = $1 and fieldname = $2",
                    item.entity_key,
                    item.fieldname,
                    item.module,
                    item.fieldtype,
                    item.label,
                    item.storage,
                    item.options,
                    item.required,
                    item.read_only,
                    item.unique_field,
                    item.default_val,
                    item.depends_on,
                    item.permlevel,
                    item.in_list_view,
                    item.in_filter,
                )
                changed = True
    deactivated_fields = [
        key
        for key, record in existing_fields.items()
        if key not in desired_fields and bool(record["is_active"])
    ]
    if deactivated_fields:
        await conn.execute(
            "update meta.field set is_active = false, updated_at = now()"
            " where (entity_key, fieldname) in (select entity_key, fieldname"
            " from unnest($1::text[], $2::text[]) as u(entity_key, fieldname))",
            [key[0] for key in deactivated_fields],
            [key[1] for key in deactivated_fields],
        )
        changed = True

    desired_views = {view.key: view for view in metadata.views}
    for view in metadata.views:
        record = existing_views.get(view.key)
        if record is None:
            await conn.execute(
                "insert into meta.view (key, entity_key, view_type, module, layout,"
                " is_active) values ($1, $2, $3, $4, $5::jsonb, true)",
                view.key,
                view.entity_key,
                view.view_type,
                view.module,
                view.layout,
            )
            changed = True
        else:
            same = (
                record["entity_key"] == view.entity_key
                and record["view_type"] == view.view_type
                and _db_json(record["layout"]) == view.layout
                and bool(record["is_active"])
            )
            if not same:
                await conn.execute(
                    "update meta.view set entity_key = $2, view_type = $3, layout = $4::jsonb,"
                    " is_active = true, updated_at = now() where key = $1",
                    view.key,
                    view.entity_key,
                    view.view_type,
                    view.layout,
                )
                changed = True
    deactivated_views = [
        key
        for key, record in existing_views.items()
        if key not in desired_views and bool(record["is_active"])
    ]
    if deactivated_views:
        await conn.execute(
            "update meta.view set is_active = false, updated_at = now()"
            " where key = any($1::text[])",
            deactivated_views,
        )
        changed = True

    installed = await conn.fetchrow(
        "select version, state from meta.installed_module where name = $1", metadata.module
    )
    if (
        installed is None
        or installed["version"] != metadata.version
        or installed["state"] != "installed"
    ):
        await conn.execute(
            "insert into meta.installed_module (name, version, state)"
            " values ($1, $2, 'installed')"
            " on conflict (name) do update set version = $2, state = 'installed',"
            " updated_at = now()",
            metadata.module,
            metadata.version,
        )
        changed = True

    if changed:
        bumped = await conn.fetchval("select meta.bump_metadata_version()")
        if bumped is None:
            raise MetadataError("meta.bump_metadata_version() returned no version")
        version = int(bumped)
        await conn.execute("select pg_notify($1, $2)", _NOTIFY_CHANNEL, metadata.module)
    else:
        version = await _current_version(conn)
    return SyncResult(
        module=metadata.module,
        changed=changed,
        version=version,
        entities=len(metadata.entities),
        fields=len(metadata.fields),
        views=len(metadata.views),
        deactivated_entities=len(deactivated_entities),
        deactivated_fields=len(deactivated_fields),
        deactivated_views=len(deactivated_views),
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
        async with conn.transaction():
            return await _sync_in_transaction(conn, metadata)
    url = database_url or os.environ.get("DATABASE_URL", "")
    if not url:
        raise MetadataError("set DATABASE_URL or pass database_url / conn")
    owned = await asyncpg.connect(url)
    try:
        async with owned.transaction():
            return await _sync_in_transaction(owned, metadata)
    finally:
        await owned.close()
