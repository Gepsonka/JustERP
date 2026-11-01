"""Per-user view preferences (issue #16, ``ARCHITECTURE.md`` §8 layer 4).

``GET/PUT /api/v1/meta/{entity}/views/{view_type}/preferences`` store the
caller's own column order and visibility, named saved filters, and default
sort in ``core.user_view_settings``. Rows are keyed by
``(tenant_id, user_id, entity_key, view_type)`` and the API never takes a
user id parameter, so a caller can only ever read or write their own
settings — never another user's, never another tenant's.

Validation runs against the compiled entity: column and sort fields must
name real fields, and every saved filter must compile with
``erp_core.filters.compile_filter`` (unknown fields, bad operators, and
over-deep trees fail with a 400 naming the problem). Payloads are
size-capped so one user cannot bloat the table.

These preferences are NOT part of the compiled tenant metadata or its
ETag: the table is not a compilation input, writes never invalidate the
metadata cache, and the frontend fetches them separately (wiring the UI
to them is a later ticket).
"""

from __future__ import annotations

import json
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.filters import FieldType, FilterField, compile_filter, tree_scope_for_table
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from fastapi import Depends, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/meta",
    tags=["preferences"],
    dependencies=[Depends(require_rate_limit)],
)

#: Hard caps so one preferences document cannot bloat the table.
_MAX_COLUMNS: Final = 100
_MAX_SAVED_FILTERS: Final = 20
_MAX_FILTER_NAME_LENGTH: Final = 80
_MAX_FILTER_JSON_BYTES: Final = 4096
_MAX_SETTINGS_JSON_BYTES: Final = 32 * 1024

#: Compiled field types that can never appear in a filter or a sort
#: (containers and server-computed values, not stored scalars).
_NON_FILTERABLE_TYPES: Final = frozenset({"table", "computed"})

_FILTERABLE_FIELDTYPES: Final[dict[str, FieldType]] = {
    "int": "int",
    "decimal": "decimal",
    "currency": "decimal",
    "percent": "decimal",
    "quantity": "decimal",
    "check": "boolean",
    "date": "date",
    "datetime": "datetime",
    "time": "time",
    "link": "uuid",
    "dynamic_link": "uuid",
    "attachment": "uuid",
    "image": "uuid",
}


class SavedFilter(BaseModel):
    """One named saved filter; the DSL is validated against the entity."""

    model_config = ConfigDict(extra="forbid")

    name: str
    filter: dict[str, Any]


class SortSpec(BaseModel):
    """Default sort: a real field plus a direction."""

    model_config = ConfigDict(extra="forbid")

    field: str
    direction: str = "asc"


class PreferencesPut(BaseModel):
    """Body for replacing the caller's preferences for one entity view."""

    model_config = ConfigDict(extra="forbid")

    columns: list[str] | None = None
    saved_filters: list[SavedFilter] = []
    default_sort: SortSpec | None = None


class PreferencesResponse(BaseModel):
    """The caller's preferences; absent rows read back as defaults."""

    model_config = ConfigDict(extra="forbid")

    columns: list[str] | None = None
    saved_filters: list[SavedFilter] = []
    default_sort: SortSpec | None = None


def _caller_user_id(ctx: CurrentContext) -> UUID:
    try:
        return UUID(ctx.user_id)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Unrecognized caller identity for {ctx.tenant_id!r}",
            field_errors=[{"field": "user_id", "message": "caller identity is not a UUID"}],
        ) from exc


async def _compiled_view(
    entity: str, view_type: str, ctx: CurrentContext, tx: TransactionContext
) -> CompiledEntity:
    """Load the compiled entity, rejecting unknown entities and view types."""
    document, _etag = await get_compiled_entity(
        tx, tenant_id=UUID(ctx.tenant_id), entity_key=entity
    )
    if view_type not in document.views:
        raise errors.NotFound(f"Unknown view {entity!r} type {view_type!r}")
    return document


def _check_columns(columns: list[str] | None, document: CompiledEntity) -> list[str] | None:
    if columns is None:
        return None
    if not columns:
        raise errors.ValidationError(
            "Preferences columns must be a non-empty list or null",
            field_errors=[{"field": "columns", "message": "must list at least one field"}],
        )
    if len(columns) > _MAX_COLUMNS:
        raise errors.ValidationError(
            f"Preferences list at most {_MAX_COLUMNS} columns",
            field_errors=[{"field": "columns", "message": f"at most {_MAX_COLUMNS} entries"}],
        )
    known = {field.name for field in document.fields}
    seen: set[str] = set()
    for name in columns:
        if not isinstance(name, str) or not name:
            raise errors.ValidationError(
                "Preferences columns must be field names",
                field_errors=[{"field": "columns", "message": "entries must be strings"}],
            )
        if name in seen:
            raise errors.ValidationError(
                f"Preferences list {name!r} twice",
                field_errors=[{"field": "columns", "message": f"duplicate entry {name!r}"}],
            )
        seen.add(name)
        if name not in known:
            raise errors.ValidationError(
                f"Unknown field {name!r} on {document.key!r}",
                field_errors=[{"field": "columns", "message": f"unknown field {name!r}"}],
            )
    return list(columns)


def _filter_fields(document: CompiledEntity) -> dict[str, FilterField]:
    """Filterable fields of one entity as ``compile_filter`` specs."""
    scope = (
        tree_scope_for_table(
            document.table,
            parent=document.tree.parent,
            max_depth=document.tree.max_depth,
        )
        if document.tree is not None
        else None
    )
    specs: dict[str, FilterField] = {}
    for field in document.fields:
        if field.type in _NON_FILTERABLE_TYPES:
            continue
        tree = scope if scope is not None and field.name == scope.parent_column else None
        if field.storage == "custom":
            specs[field.name] = FilterField(name=field.name, column="custom", custom_key=field.name)
        else:
            specs[field.name] = FilterField(
                name=field.name,
                column=field.name,
                fieldtype=_FILTERABLE_FIELDTYPES.get(field.type, "text"),
                tree=tree,
            )
    return specs


def _check_saved_filters(
    saved: list[SavedFilter], document: CompiledEntity, *, tenant_id: UUID
) -> list[dict[str, Any]]:
    if len(saved) > _MAX_SAVED_FILTERS:
        raise errors.ValidationError(
            f"Preferences keep at most {_MAX_SAVED_FILTERS} saved filters",
            field_errors=[
                {"field": "saved_filters", "message": f"at most {_MAX_SAVED_FILTERS} entries"}
            ],
        )
    specs = _filter_fields(document)
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in saved:
        name = entry.name.strip() if isinstance(entry.name, str) else ""
        if not name or len(name) > _MAX_FILTER_NAME_LENGTH:
            raise errors.ValidationError(
                "Saved filter names must be 1-80 characters",
                field_errors=[
                    {
                        "field": "saved_filters",
                        "message": "names must be 1-80 characters",
                    }
                ],
            )
        if name in seen:
            raise errors.ValidationError(
                f"Duplicate saved filter {name!r}",
                field_errors=[{"field": "saved_filters", "message": f"duplicate name {name!r}"}],
            )
        seen.add(name)
        raw = json.dumps(entry.filter, sort_keys=True, separators=(",", ":"))
        if len(raw.encode()) > _MAX_FILTER_JSON_BYTES:
            raise errors.ValidationError(
                f"Saved filter {name!r} is too large",
                field_errors=[
                    {
                        "field": "saved_filters",
                        "message": f"filter {name!r} exceeds {_MAX_FILTER_JSON_BYTES} bytes",
                    }
                ],
            )
        # The real validator: unknown fields, bad operators, and over-deep
        # trees fail here with a 400 naming the problem. Tree walks are
        # tenant-scoped at execution; validation binds the caller's tenant
        # so the same leaf compiles (unknown ids only fail at list time).
        compile_filter(entry.filter, fields=specs, tenant_id=tenant_id)
        cleaned.append({"name": name, "filter": entry.filter})
    return cleaned


def _check_sort(sort: SortSpec | None, document: CompiledEntity) -> dict[str, Any] | None:
    if sort is None:
        return None
    if sort.direction not in ("asc", "desc"):
        raise errors.ValidationError(
            "Sort direction must be 'asc' or 'desc'",
            field_errors=[{"field": "default_sort", "message": "direction must be asc or desc"}],
        )
    sortable = {field.name for field in document.fields if field.type not in _NON_FILTERABLE_TYPES}
    if sort.field not in sortable:
        raise errors.ValidationError(
            f"Cannot sort {document.key!r} by {sort.field!r}",
            field_errors=[{"field": "default_sort", "message": f"unknown field {sort.field!r}"}],
        )
    return {"field": sort.field, "direction": sort.direction}


def _settings_name(user_id: UUID, entity: str, view_type: str) -> str:
    """Unique ``name`` for the standard-columns unique constraint (§6.2)."""
    return f"{user_id}/{entity}/{view_type}"


@router.get(
    "/{entity}/views/{view_type}/preferences",
    response_model=PreferencesResponse,
    summary="Read the caller's view preferences (column order, filters, sort)",
    responses={
        404: {"description": "Unknown entity or view type."},
    },
)
async def read_preferences(
    entity: str, view_type: str, ctx: CurrentContext, tx: TransactionContext
) -> PreferencesResponse:
    """Return the caller's preferences for one entity view (defaults when unset)."""
    await _compiled_view(entity, view_type, ctx, tx)
    user_id = _caller_user_id(ctx)
    row = await tx.connection.fetchrow(
        "select settings from core.user_view_settings"
        " where tenant_id = $1::uuid and user_id = $2 and entity_key = $3 and view_type = $4",
        ctx.tenant_id,
        user_id,
        entity,
        view_type,
    )
    if row is None:
        return PreferencesResponse()
    raw = row["settings"]
    try:
        settings = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise errors.IntegrationError("Stored preferences are not valid JSON") from exc
    saved = [
        SavedFilter(name=str(item.get("name")), filter=dict(item.get("filter", {})))
        for item in settings.get("saved_filters", [])
        if isinstance(item, dict)
    ]
    sort_raw = settings.get("default_sort")
    return PreferencesResponse(
        columns=list(settings["columns"]) if settings.get("columns") is not None else None,
        saved_filters=saved,
        default_sort=SortSpec(**sort_raw) if isinstance(sort_raw, dict) else None,
    )


@router.put(
    "/{entity}/views/{view_type}/preferences",
    response_model=PreferencesResponse,
    status_code=status.HTTP_200_OK,
    summary="Replace the caller's view preferences",
    responses={
        400: {"description": "Unknown field, bad filter, or oversized payload."},
        404: {"description": "Unknown entity or view type."},
    },
)
async def write_preferences(
    entity: str,
    view_type: str,
    body: PreferencesPut,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> PreferencesResponse:
    """Validate against the compiled entity and upsert the caller's row only."""
    document = await _compiled_view(entity, view_type, ctx, tx)
    user_id = _caller_user_id(ctx)
    settings: dict[str, Any] = {
        "columns": _check_columns(body.columns, document),
        "saved_filters": _check_saved_filters(
            body.saved_filters, document, tenant_id=UUID(ctx.tenant_id)
        ),
        "default_sort": _check_sort(body.default_sort, document),
    }
    raw = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    if len(raw.encode()) > _MAX_SETTINGS_JSON_BYTES:
        raise errors.ValidationError(
            "Preferences are too large",
            field_errors=[
                {
                    "field": "body",
                    "message": f"settings exceed {_MAX_SETTINGS_JSON_BYTES} bytes",
                }
            ],
        )
    await tx.connection.execute(
        "insert into core.user_view_settings"
        " (tenant_id, name, user_id, entity_key, view_type, settings, created_by)"
        " values ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7)"
        " on conflict (tenant_id, user_id, entity_key, view_type) do update"
        " set settings = excluded.settings, modified_at = now(), modified_by = excluded.created_by",
        ctx.tenant_id,
        _settings_name(user_id, entity, view_type),
        user_id,
        entity,
        view_type,
        raw,
        user_id,
    )
    # No metadata invalidation: preferences are not a compilation input (§8
    # layer 4) and never join the compiled document or its ETag.
    return PreferencesResponse(
        columns=settings["columns"],
        saved_filters=[
            SavedFilter(name=item["name"], filter=item["filter"])
            for item in settings["saved_filters"]
        ],
        default_sort=SortSpec(**settings["default_sort"])
        if settings["default_sort"] is not None
        else None,
    )
