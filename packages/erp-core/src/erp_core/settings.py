"""Per-tenant singleton settings snapshots (issue #37, ``ARCHITECTURE.md`` §20).

A singleton entity keeps exactly one document per tenant. This module builds
the frozen, typed snapshot hooks read through
:meth:`HookContext.settings`: a Pydantic model derived from the same
compiled fields as the resource write model (``erp_api.models.WriteSpec``),
with every field defaulting to the compiled default (or ``None``) so a
tenant without a stored document still reads usable settings.

Reading settings never writes: a missing document yields the defaults
without creating a row. Snapshots are cached per ``(tenant, entity, etag)``
next to the write-spec cache, and ``RequestHookContext`` additionally
caches one snapshot per request so a hook reading twice costs one query.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, create_model

from erp_core.metadata.compiler import CompiledEntity, CompiledField

__all__ = [
    "build_settings_model",
    "get_settings_model",
    "settings_defaults",
    "snapshot_from_stored",
]

#: Fields the snapshot covers: scalar storage the settings row carries.
#: ``table`` children live in child tables (never in the row), and
#: ``read_only``/``computed`` fields are server-managed — the same field
#: set the write model accepts, minus child tables.
_SNAPSHOT_STORAGES: Final = frozenset({"column", "custom"})

_TEXT_TYPES: Final = frozenset({"data", "text", "small_text", "long_text", "code", "password"})

_DECIMAL_TYPES: Final = frozenset({"decimal", "currency", "percent", "quantity", "float"})

_SETTINGS_MODEL_CACHE_MAX_SIZE: Final = 512

_cache: OrderedDict[tuple[str, str, str], type[BaseModel]] = OrderedDict()
_cache_lock = threading.Lock()


def _snapshotted(item: CompiledField) -> bool:
    """Whether a compiled field joins the settings snapshot."""
    return (
        item.storage in _SNAPSHOT_STORAGES
        and item.type != "table"
        and item.type != "computed"
        and not item.read_only
    )


def _python_type(item: CompiledField) -> Any:
    """Map a compiled field onto a snapshot annotation.

    Mirrors ``erp_api.models.python_type_for``: both derive from the same
    compiled fields, so the snapshot and the write model always agree.
    """
    if item.type in _TEXT_TYPES:
        return str
    if item.type == "int":
        return int
    if item.type in _DECIMAL_TYPES:
        return Decimal
    if item.type == "check":
        return bool
    if item.type == "date":
        return date
    if item.type == "datetime":
        return datetime
    if item.type == "time":
        return time
    if item.type == "select":
        options = item.options or {}
        choices = options.get("choices", options.get("options"))
        if (
            isinstance(choices, list)
            and choices
            and all(isinstance(choice, str) for choice in choices)
        ):
            return str
        return str
    if item.type in ("link", "dynamic_link"):
        return UUID
    return Any


def build_settings_model(entity: CompiledEntity) -> type[BaseModel]:
    """Build the frozen snapshot model for one compiled singleton entity."""
    definitions: dict[str, Any] = {}
    for item in entity.fields:
        if not _snapshotted(item):
            continue
        default = item.default if item.default is not None else None
        annotation = _python_type(item)
        if default is None:
            annotation = annotation | None
        definitions[item.name] = (annotation, Field(default=default))
    model = cast(
        "type[BaseModel]",
        create_model(
            f"{entity.key.replace('.', '_')}Settings",
            __config__=ConfigDict(frozen=True, extra="forbid"),
            **definitions,
        ),
    )
    return model


def get_settings_model(
    tenant_id: str, entity_key: str, entity: CompiledEntity, etag: str
) -> type[BaseModel]:
    """Return the cached snapshot model for one tenant, entity and metadata state."""
    cache_key = (tenant_id, entity_key, etag)
    with _cache_lock:
        cached = _cache.get(cache_key)
        if cached is not None:
            _cache.move_to_end(cache_key)
            return cached
    model = build_settings_model(entity)
    with _cache_lock:
        _cache[cache_key] = model
        _cache.move_to_end(cache_key)
        while len(_cache) > _SETTINGS_MODEL_CACHE_MAX_SIZE:
            _cache.popitem(last=False)
    return model


def settings_defaults(entity: CompiledEntity) -> dict[str, Any]:
    """Default values for every snapshotted field (lazy creation + fill)."""
    return {
        item.name: item.default if item.default is not None else None
        for item in entity.fields
        if _snapshotted(item)
    }


def snapshot_from_stored(
    model: type[BaseModel], entity: CompiledEntity, stored: dict[str, Any]
) -> BaseModel:
    """Build a snapshot: compiled defaults overlaid with the stored row.

    Unknown stored keys are ignored (extra columns, dropped fields) so an
    older snapshot shape never breaks on newer rows.
    """
    values = settings_defaults(entity)
    allowed = set(model.model_fields)
    for key, value in stored.items():
        if key in allowed:
            values[key] = value
    return model(**values)
