"""Request models generated from compiled metadata (issue #10, §12).

Every write goes through a Pydantic model built from the entity's compiled
fields (`pydantic.create_model` with ``extra="forbid"``): unknown fields are
rejected, read-only standard columns and ``read_only`` metadata fields are
never writable, and types/defaults come from the metadata. Models are cached
per ``(tenant_id, entity_key, etag)`` — the ETag already folds the metadata
version and the tenant's customization fingerprint together, so a metadata
change transparently builds a new model.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from erp_core.custom_entities.source import RecordSource
from erp_core.filters import TreeScope
from erp_core.kernel.schema.field_types import UNSTORED_TYPES
from erp_core.metadata.compiler import CompiledEntity, CompiledField
from erp_core.weighted_cache import WeightedCache
from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    create_model,
)

__all__ = [
    "READABLE_STANDARD_FIELDS",
    "STANDARD_COLUMNS",
    "WriteSpec",
    "get_write_spec",
    "python_type_for",
    "serialize_document",
]

#: Physical columns every entity table owns (§6.2). None is writable in v0:
#: identity and lifecycle state are engine-managed (naming allocates `name`,
#: submit/cancel arrive later and own `docstatus`).
STANDARD_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "tenant_id",
        "name",
        "docstatus",
        "workflow_state",
        "owner_id",
        "created_at",
        "created_by",
        "modified_at",
        "modified_by",
        "version",
        "custom",
        "deleted_at",
    }
)

#: Standard columns exposed when reading, with their response types.
READABLE_STANDARD_FIELDS: dict[str, Any] = {
    "id": UUID,
    "tenant_id": UUID,
    "name": str,
    "docstatus": int,
    "workflow_state": str | None,
    "owner_id": UUID | None,
    "created_at": datetime,
    "created_by": UUID | None,
    "modified_at": datetime,
    "modified_by": UUID | None,
    "version": int,
    "deleted_at": datetime | None,
}

_TEXT_TYPES: frozenset[str] = frozenset(
    {"data", "text", "long_text", "rich_text", "attachment", "image"}
)
_DECIMAL_TYPES: frozenset[str] = frozenset({"decimal", "currency", "percent", "quantity"})

#: What the write specs may weigh together: fields and choices, which is what the
#: validators behind them grow with.
_MODEL_CACHE_WEIGHT: Final = 40_000
_model_cache: WeightedCache[tuple[str, str, str], WriteSpec] = WeightedCache(_MODEL_CACHE_WEIGHT)


def _bare_id(value: Any) -> Any:
    """An id without the spaces around it. A blank one is refused; ``null`` empties the field."""
    return value.strip() if isinstance(value, str) else value


#: The id of a record in a ``data`` field. However it is written, it is stored
#: and compared in one form (issue #501).
RecordId: Final = Annotated[UUID, BeforeValidator(_bare_id)]
OptionalRecordId: Final = Annotated[UUID | None, BeforeValidator(_bare_id)]


def _select_choices(field: CompiledField) -> list[str] | None:
    options = field.options
    if not isinstance(options, dict):
        return None
    choices = options.get("choices", options.get("options"))
    if isinstance(choices, list) and choices and all(isinstance(item, str) for item in choices):
        return [item for item in choices if isinstance(item, str)]
    return None


def python_type_for(field: CompiledField) -> Any:
    """Map a metadata field type onto a Pydantic field annotation (§7.2)."""
    if field.type == "attachment":
        # Virtual field (§20): files live in ``core.attachment`` and are
        # bound to the parent by the resource layer, so the parent model
        # only carries the claimed attachment ids.
        return list[str] | None
    if field.type == "image":
        # Virtual field (§20): one attachment id or null, like ``attachment``.
        return str | None
    if field.holds_id:
        return RecordId if field.required else OptionalRecordId
    if field.type in _TEXT_TYPES:
        return str
    if field.type == "int":
        return int
    if field.type in _DECIMAL_TYPES:
        return Decimal
    if field.type == "check":
        return bool
    if field.type == "date":
        return date
    if field.type == "datetime":
        return datetime
    if field.type == "time":
        return time
    if field.type == "select":
        choices = _select_choices(field)
        if choices is not None:
            return Literal[tuple(choices)]
        return str
    if field.type in ("link", "dynamic_link"):
        # ``dynamic_link`` holds a UUID too (issue #25): the target entity key
        # lives in a sibling column named by the field's ``entity_field``
        # option, and the sibling value resolves which entity to validate.
        return UUID
    if field.type == "table":
        # Rows are validated per row against the child entity's write model
        # in the resource layer; here the shape is a list of mappings.
        return list[dict[str, Any]]
    # dynamic_link, multi_select, json and future types: accepted as
    # JSON and stored as-is; per-type deep validation arrives with the
    # field-type hardening tickets.
    return Any


def _stored_default(field: CompiledField) -> Any:
    """The default as a sent value would arrive.

    A column's type makes the two alike. JSON does not: ``19.99`` beside
    ``"19.99"``, and a moment without its offset.
    """
    default: Any = field.default
    if default is None or field.storage != "custom":
        return default
    if field.type in _DECIMAL_TYPES and isinstance(default, int | float):
        return Decimal(str(default))
    if field.type == "datetime" and isinstance(default, str):
        return datetime.fromisoformat(default)
    return default


def _fixed_default(field: CompiledField) -> Any:
    """The default of a read-only custom field, read as the write model reads a sent value.

    One that no longer fits (a choice that was removed) stays as it is.
    """
    try:
        value = TypeAdapter(python_type_for(field)).validate_python(_stored_default(field))
    except ValidationError:
        return field.default
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return value


class WriteSpec:
    """Everything the resource routes need to accept and store one entity."""

    def __init__(self, entity: CompiledEntity) -> None:
        definitions: dict[str, Any] = {}
        #: Defaults of read-only custom fields, which no write model takes. A
        #: column has its default in the database; these are written by hand.
        self.fixed_defaults: dict[str, Any] = {}
        self.entity_key: str = entity.key
        #: What a person knows each field by, for messages about it.
        self.labels: dict[str, str] = {item.name: item.label for item in entity.fields}
        self.read_only: set[str] = set(STANDARD_COLUMNS)
        self.column_fields: list[str] = []
        self.custom_fields: list[str] = []
        #: Where the records of an entity made in the app are read from (ADR 0016).
        self.source: RecordSource | None = entity.source
        #: Stored fields that conditions and sorting find as a column of what the
        #: statement reads from. The value itself may still be in ``custom``.
        self.selectable: frozenset[str] = frozenset(
            item.name
            for item in entity.fields
            if item.type not in UNSTORED_TYPES and entity.is_selectable(item)
        )
        self.allow_on_submit: set[str] = set()
        self.required: set[str] = set()
        #: ``table`` field name -> child entity key. Read-only tables stay
        #: listed (reads, deletes, timeline and amend copy them) but the
        #: write split routes them through ``validate_write_values`` via
        #: :attr:`writable_child_targets`, so client rows are a 400.
        self.child_targets: dict[str, str] = {}
        #: ``attachment``/``image`` field name -> field type. Attachment fields
        #: are writable but virtual (§20): the ids live in ``core.attachment``
        #: and are claimed by the resource layer, never stored on the parent.
        self.attachment_fields: dict[str, str] = {}
        self.is_child: bool = entity.is_child
        #: Column fields flagged ``in_list_view``: the metadata sync keeps a
        #: ``(tenant_id, column, id)`` access-path index for each (ADR 0006),
        #: so these are the non-standard fields keyset paging can rely on.
        self.in_list_view: set[str] = set()
        #: Entity ``search_fields`` from metadata (may name standard columns
        #: like ``name`` or the title field).
        self.search_fields: list[str] = list(entity.search_fields or [])
        #: Fields whose column always holds a value: emptying one stores the
        #: empty value of its type or is refused (:mod:`erp_api.resource.emptying`).
        self.not_null: frozenset[str] = frozenset(
            item.name for item in entity.fields if item.not_null
        )
        #: Text fields in which an empty text is no value.
        self.no_blank: frozenset[str] = frozenset(
            item.name
            for item in entity.fields
            if item.type in ("data", "text", "long_text", "rich_text")
            and (item.required or (item.needs_value and item.default is not None))
        )
        for item in entity.fields:
            if item.type == "computed":
                # Virtual with no storage (derived by controllers): never
                # writable, never selected (issue #274). Stays in
                # ``read_only`` so writes reject it as read-only, not unknown.
                self.read_only.add(item.name)
                continue
            if item.type == "table":
                if item.target:
                    self.child_targets[item.name] = item.target
                if item.read_only:
                    # Read-only child tables still read (rows join from the
                    # child table) but never accept rows from the client.
                    self.read_only.add(item.name)
                    continue
                if item.allow_on_submit:
                    self.allow_on_submit.add(item.name)
                if item.required:
                    self.required.add(item.name)
                # Rows are validated and stored by the resource layer, so the
                # parent model accepts an omitted table field as no rows.
                definitions[item.name] = (python_type_for(item), Field(default=None))
                continue
            if item.type in ("attachment", "image"):
                self.attachment_fields[item.name] = item.type
                if item.read_only:
                    # Read-only files still read (claimed ids resolve
                    # through ``core.attachment``) but never accept claims.
                    self.read_only.add(item.name)
                    continue
                if item.allow_on_submit:
                    self.allow_on_submit.add(item.name)
                if item.required:
                    self.required.add(item.name)
                # Claimed by the resource layer after the write; the parent
                # model accepts the ids (attachment) or one id (image).
                definitions[item.name] = (python_type_for(item), Field(default=None))
                continue
            if item.read_only:
                # Stored but server-managed (issue #274, e.g. Bin balances):
                # readable, filterable and sortable, never writable. Track
                # storage like a writable field so reads select it; skip the
                # write model so creates and patches keep rejecting it.
                self.read_only.add(item.name)
                self._store(item)
                if item.storage == "custom" and item.default is not None:
                    self.fixed_defaults[item.name] = _fixed_default(item)
                continue
            if item.allow_on_submit:
                self.allow_on_submit.add(item.name)
            annotation = python_type_for(item)
            if item.required:
                self.required.add(item.name)
            default = _stored_default(item)
            if item.required and default is None:
                definitions[item.name] = (annotation, Field())
            elif item.storage == "custom" and default is not None:
                # Read as a sent value would be, so both are stored alike (a
                # column default is the database's own).
                definitions[item.name] = (
                    annotation,
                    Field(default=default, validate_default=True),
                )
            else:
                definitions[item.name] = (annotation, Field(default=default))
            self._store(item)
        self.model = create_model(
            f"{entity.key.replace('.', '_')}Write",
            __config__=ConfigDict(extra="forbid"),
            **definitions,
        )
        # PATCH validates only the fields the caller sends, so the partial
        # model keeps the same types but nothing is required.
        partial_definitions: dict[str, Any] = {
            name: (annotation, Field(default=None)) for name, (annotation, _) in definitions.items()
        }
        self.partial_model = create_model(
            f"{entity.key.replace('.', '_')}Patch",
            __config__=ConfigDict(extra="forbid"),
            **partial_definitions,
        )
        self.writable: set[str] = set(definitions)
        #: ``table`` field name -> child entity key for tables the client may
        #: write. The create/patch split uses this view (not
        #: :attr:`child_targets`): a read-only table key stays in the parent
        #: payload so :func:`validate_write_values` rejects it as read-only
        #: instead of reaching the child-row pipeline.
        self.writable_child_targets: dict[str, str] = {
            name: target
            for name, target in self.child_targets.items()
            if name not in self.read_only
        }
        self.field_types: dict[str, str] = {
            item.name: item.type
            for item in entity.fields
            if item.name in self.writable
            or (item.name in self.read_only and item.type != "computed")
        }
        #: ``data`` fields that hold the id of a record: they filter as one.
        self.id_fields: frozenset[str] = frozenset(
            item.name for item in entity.fields if item.holds_id
        )
        #: Tree walk scope for ``descendant_of``/``ancestor_of`` (issue
        #: #263): set when the compiled entity declares ``tree``, so the
        #: parent link field filters through the recursive CTE.
        self.tree_scope: TreeScope | None = entity.tree_scope

    def _store(self, item: CompiledField) -> None:
        """Note where a stored field's value is."""
        (self.custom_fields if item.storage == "custom" else self.column_fields).append(item.name)
        if item.in_list_view and item.name in self.selectable:
            self.in_list_view.add(item.name)

    def split_storage(self, values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Split validated values into ``(column_values, custom_values)``.

        ``table`` values are excluded from both: child rows live in the
        child table and are written by the resource layer, never as parent
        columns. ``attachment``/``image`` values are excluded the same way:
        their ids live in ``core.attachment`` and are claimed after the write.
        """
        custom_names = set(self.custom_fields)
        table_names = set(self.child_targets)
        attachment_names = set(self.attachment_fields)
        columns = {
            k: v
            for k, v in values.items()
            if k not in custom_names and k not in table_names and k not in attachment_names
        }
        custom = {k: v for k, v in values.items() if k in custom_names}
        return columns, custom


def get_write_spec(tenant_id: str, entity_key: str, entity: CompiledEntity, etag: str) -> WriteSpec:
    """Return the cached write spec for one tenant, entity and metadata state."""
    cache_key = (tenant_id, entity_key, etag)
    if (cached := _model_cache.get(cache_key)) is not None:
        return cached
    spec = WriteSpec(entity)
    choices = sum(len(_select_choices(item) or ()) for item in entity.fields)
    _model_cache.put(cache_key, spec, len(entity.fields) + choices)
    return spec


def serialize_document(row: Mapping[str, Any], custom: Mapping[str, Any]) -> dict[str, Any]:
    """Render one stored row as a flat JSON document (custom fields merged)."""
    document: dict[str, Any] = {}
    for key, value in row.items():
        if key == "custom":
            continue
        document[key] = _serialize_scalar(value)
    for key, value in custom.items():
        document[key] = _serialize_scalar(value)
    return document


def _serialize_scalar(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _serialize_scalar(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_serialize_scalar(item) for item in value]
    return value
