"""Compiled metadata for one tenant and entity (``ARCHITECTURE.md`` §7.5, §12).

Layers, in order (later layers win; every layer is validated, never
silently ignored):

1. **Base**: field rows from ``meta.field`` with the link ``target``
   restored from the entity ``definition`` JSON (the raw YAML, §7.3).
   The form and list views default to synthesized layouts built from the
   field list; stored ``meta.view`` layouts win when present.
2. **Module patches**: ``meta.patch`` rows for this entity (``entity_patch``
   kind) applied in module dependency order — the caller passes
   ``module_order`` (or the process calls :func:`set_module_order` once at
   startup); without one the patch modules sort alphabetically, which
   coincides with the resolver tie-break. Patches from modules that are
   not enabled for the tenant are skipped. ``view_patch`` rows retarget
   stored (or synthesized) view layouts, also in dependency order.
3. **Tenant customizations**: ``meta.customization`` rows for this tenant
   and target in creation order — ``custom_field`` rows first (they add
   ``storage: custom`` fields that also join stored layouts), then
   ``property_override`` rows (tightening-only), then ``workflow`` rows
   (the tenant's replacement workflow, ceiling-checked), then
   ``view_patch`` rows (layout operations). A bad row
   raises :class:`MetadataCompileError` naming the entity and the layer.

The result is one JSON document per entity: properties, ordered fields,
the form and list views, the naming rule, and the effective workflow
(module ``meta.workflow`` row plus the tenant's ``workflow``
customization, §16). Permissions are *not* part
of the document: the effective grants stay resolved per request by
``PermissionStore.for_entity`` (module rows plus the tenant's
``permission_rule``/``record_rule`` customizations, tighten-only). Derived
artifacts all read the compiled document and nothing else: the Pydantic
write model (``apps/api/src/erp_api/models.py``), the SQL column map
(:func:`sql_column_map`), and the Zod-ready schema description the web
frontend builds its forms from (``packages/engine-web/src/schema.ts``).

Caching is an in-process LRU keyed by
``(tenant_id, entity_key, metadata_version, customization_fingerprint)``.
The fingerprint covers the tenant's own customization rows because those
never bump the global metadata version. Entries are evicted by the
``meta_changed`` listener (:func:`start_meta_invalidation_listener`): a
kernel after-write hook on every compilation input table
(:mod:`erp_core.kernel.meta_changed`, issue #361) publishes on the channel
once the writing transaction commits, the payload ``tenant_id`` /
``entity_key`` selects the affected entries, and the listener reconnects
with backoff — clearing the whole cache after a reconnect, because
notifications may have been missed — without ever blocking requests.

Debugging a stale cache: check the ETag (``version:fingerprint``) on
``GET /api/v1/meta/{entity}`` against ``meta.metadata_version`` and the
tenant's ``meta.customization`` rows; a tenant write that never moved the
fingerprint means the write went to another tenant (the engine's tenant scoping) or another
target; a version bump no replica picked up means the ``meta_changed``
listener is down (see the ``meta-changed-listener`` task logs).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict
from typing import Annotated, Any, Final
from uuid import UUID

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema
from pydantic.json_schema import SkipJsonSchema
from pydantic.types import GetPydanticSchema
from pydantic_core import core_schema

from erp_core import errors
from erp_core.custom_entities.applied import CustomEntity, applied_entities, applied_entity
from erp_core.custom_entities.names import NAMESPACE, is_custom
from erp_core.custom_entities.source import RecordSource, record_source
from erp_core.custom_values import default_problem
from erp_core.data.checked import CheckedConnection
from erp_core.db import EngineConnection, EngineSettings, EngineTransaction
from erp_core.filters import TreeScope, tree_scope_for_table
from erp_core.i18n.catalog import LocalizedText
from erp_core.i18n.metadata_labels import select_choices
from erp_core.kernel.audit import audit_table
from erp_core.kernel.catalog_hooks import mark_catalog_hooks_stale
from erp_core.kernel.schema.field_types import UNSTORED_TYPES, holds_record_id
from erp_core.metadata.customizations import (
    CUSTOMIZATION_KINDS,
    OVERRIDABLE_FIELD_PROPERTIES,
    validate_customization_payload,
)
from erp_core.metadata.patches import (
    FIELD_TYPES,
    FILE_FIELD_TYPES,
    PatchError,
    apply_entity_patch,
    apply_view_patch,
)
from erp_core.metadata.sync import entity_rows
from erp_core.naming import NamingRule, is_fixed_series, validate_naming_rule
from erp_core.realtime import supervise_channel_listener
from erp_core.weighted_cache import WeightedCache

__all__ = [
    "CompiledEntity",
    "CompiledField",
    "CompiledView",
    "LedgerConfig",
    "MetadataCompileError",
    "TreeConfig",
    "compile_entity_document",
    "compute_etag",
    "customization_fingerprint",
    "documents_with_rows_of",
    "enabled_patch_modules",
    "get_compiled_entities",
    "get_compiled_entity",
    "invalidate_all_cached",
    "invalidate_cached_entity",
    "set_module_order",
    "sql_column_map",
    "start_meta_invalidation_listener",
]

logger = logging.getLogger(__name__)

#: Customization kinds this compiler resolves (§8). ``permission_rule`` and
#: ``record_rule`` stay resolved per request by ``PermissionStore``; the
#: remaining kinds have no metadata consumer yet and are ignored.
_CUSTOM_FIELD_KIND: Final = "custom_field"
_NAMING_OVERRIDE_KIND: Final = "naming_override"
_PROPERTY_OVERRIDE_KIND: Final = "property_override"
#: What the tenant sets on a row type that shows in the tables of its documents.
_ROW_TYPE_KINDS: Final = (_CUSTOM_FIELD_KIND, _PROPERTY_OVERRIDE_KIND)
#: The module of a tenant's custom fields in a compiled document.
_TENANT_MODULE: Final = "tenant"
#: Types of custom fields that are no column of a table.
_NO_COLUMN_TYPES: Final = frozenset({"table", "attachment", "image", "computed"})
_VIEW_PATCH_CUSTOMIZATION_KIND: Final = "view_patch"

#: Tenant kinds resolved per request by ``PermissionStore`` (§8 layer 3).
#: They are validated here (clear error at compile time) but never merged
#: into the document.
_PERMISSION_RULE_KIND: Final = "permission_rule"
_RECORD_RULE_KIND: Final = "record_rule"
_WORKFLOW_KIND: Final = "workflow"

#: Patch kind read from ``meta.patch`` for the entity layer (§10.1).
_ENTITY_PATCH_KIND: Final = "entity_patch"

#: Patch kind read from ``meta.patch`` for stored/synthesized view layouts.
_VIEW_PATCH_KIND: Final = "view_patch"

#: Field properties a ``property_override`` customization may name (§8).
#: The tighten-only table (``customizations.TIGHTENING_RULES``) decides the
#: direction; ``type``/``target``/``storage`` are listed so they fail with an
#: immutability error naming the property instead of "unknown property".
_OVERRIDABLE_FIELD_PROPERTIES: Final = OVERRIDABLE_FIELD_PROPERTIES

#: Coalescing cap for pending invalidation scopes (proof: burst test).
_PENDING_SCOPE_CAP: Final = 1024


class MetadataCompileError(errors.ValidationError):
    """A layer failure with the entity and layer that broke compilation.

    ``erp metadata compile --check`` and the API error mapping turn this
    into ``FAIL <tenant>:<entity>: [<layer>] <detail>`` so the broken
    layer is visible without re-running the compiler by hand.
    """

    def __init__(
        self,
        message: str,
        *,
        entity_key: str,
        layer: str,
        field_errors: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(f"[{entity_key}][{layer}] {message}", field_errors=field_errors)
        self.entity_key = entity_key
        self.layer = layer


#: Process-global module dependency order used when ``get_compiled_entity``
#: is not given one (set once at startup; the module loader owns it).
_MODULE_ORDER: tuple[str, ...] | None = None


def set_module_order(order: Sequence[str] | None) -> None:
    """Set the process-global module dependency order (startup hook).

    The module loader calls this once with ``result.order`` so patch
    application follows the same topological order as module registration.
    Pass ``None`` to fall back to alphabetical order (which coincides with
    the resolver tie-break and matches today's module set).
    """
    global _MODULE_ORDER
    _MODULE_ORDER = tuple(order) if order is not None else None


def resolve_patch_order(
    patch_modules: Sequence[str],
    *,
    module_order: Sequence[str] | None = None,
    entity_key: str = "?",
) -> list[str]:
    """Return the dependency order covering ``patch_modules``.

    The explicit ``module_order`` (or the process-global one) wins; any
    other order is an error so a misconfigured loader surfaces instead of
    silently applying patches in the wrong sequence. Without an order the
    modules sort alphabetically (deterministic and matching the resolver
    tie-break).
    """
    modules = list(dict.fromkeys(patch_modules))
    order = list(module_order) if module_order is not None else None
    if order is None:
        order = list(_MODULE_ORDER) if _MODULE_ORDER is not None else sorted(modules)
    unknown = [module for module in modules if module not in order]
    if unknown:
        raise MetadataCompileError(
            f"module(s) {unknown} have patches but are missing from the "
            f"resolved module order {order}",
            entity_key=entity_key,
            layer="module-order",
        )
    return sorted(modules, key=order.index)


def check_patch_sequence(
    patch_modules: Sequence[str],
    *,
    entity_key: str,
    module_order: Sequence[str],
) -> None:
    """Reject a patch sequence that violates ``module_order``.

    ``compile_entity_document`` validates the order it is given instead of
    re-sorting: applying patches in the wrong dependency sequence is a
    layer error, not something to paper over. Callers that read rows in
    storage order sort first (see ``get_compiled_entity``).
    """
    rank = {module: index for index, module in enumerate(module_order)}
    previous: str | None = None
    for module in patch_modules:
        if previous is not None and rank[module] < rank[previous]:
            raise MetadataCompileError(
                f"patch from module {module!r} is ordered after module "
                f"{previous!r}, but the dependency order requires "
                f"{module_order}",
                entity_key=entity_key,
                layer=f"module-patch:{module}",
            )
        previous = module


#: Views with a synthesized fallback. Stored layouts win when present;
#: missing form/list layouts are synthesized from the field list so the
#: frontend can always render from this response alone. Kanban and
#: calendar views never synthesize: without a stored layout (and, for the
#: calendar, a date field on the entity) the frontend offers no such view.
_COMPILED_VIEW_TYPES: Final = ("form", "list", "kanban", "calendar")

_FIELD_NAME: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_NOTIFY_CHANNEL: Final = "meta_changed"

#: What the compiled documents may weigh together, in characters of their JSON. In
#: memory they take several times that.
_CACHE_WEIGHT: Final = 16_000_000

type JsonValue = str | int | float | bool | list["JsonValue"] | dict[str, "JsonValue"] | None
"""JSON values stored in ``meta`` JSONB columns (options, layouts, payloads)."""


class LineOf(BaseModel):
    """The other document's line that a field of a child row names (issue #501)."""

    model_config = ConfigDict(extra="forbid")

    #: Field of the row's own document that names the other document.
    document: str
    #: Child entity of the line.
    entity: str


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
    ignore_user_permissions: bool = False
    depends_on: str | None = None
    permlevel: int = 0
    allow_on_submit: bool = False
    personal_data: bool = False
    server_default: bool = False
    #: Not ``required``, and yet not to be emptied: its column always holds a
    #: value and nothing in its type says "empty" (:func:`_needs_value`). The
    #: form marks it like a required field; a new document may still leave it
    #: out, because a default or a hook fills it.
    needs_value: bool = False
    in_list_view: bool = False
    in_filter: bool = False
    #: A ``data`` field whose column is a uuid: it holds the id of a record.
    holds_id: bool = False
    line_of: LineOf | None = None
    #: The column always holds a value. For the write path only: clients get
    #: what follows from it, ``needs_value``.
    not_null: SkipJsonSchema[bool] = Field(default=False, exclude=True)


class CompiledView(BaseModel):
    """One resolved view layout, stored or synthesized (§7.4 element ids)."""

    model_config = ConfigDict(extra="forbid")

    key: str
    view_type: str
    layout: list[dict[str, JsonValue]]


class LedgerConfig(BaseModel):
    """The compiled ``ledger`` block of an append-only entity (§20, issue #46).

    ``dimensions`` key the generated ``<table>_balance`` cache, ``amounts``
    are the numeric fields summed into it, and ``allow_negative`` decides
    whether a posting may drive a cached balance below zero. Compiled
    from the entity ``definition`` and validated against the final field
    list, so a module patch or tenant customization that removes a
    dimension fails here with the entity and layer instead of corrupting
    postings later.
    """

    model_config = ConfigDict(extra="forbid")

    dimensions: list[str] = Field(min_length=1)
    amounts: list[str] = Field(min_length=1)
    allow_negative: bool = False


class TreeConfig(BaseModel):
    """The compiled ``tree`` block of a hierarchical entity (§7, issue #263).

    ``parent`` names the self-link column field that holds the parent;
    ``max_depth`` caps the root-to-leaf chain (the root counts as 1).
    Compiled from the entity ``definition`` and validated against the
    final field list, so a module patch or tenant customization that
    drops or retargets the parent fails here with the entity and layer
    instead of corrupting tree reads later.
    """

    model_config = ConfigDict(extra="forbid")

    parent: str
    max_depth: int = 32


#: Text for a reader whose language the API knows; clients get a string.
_ServedText = Annotated[
    LocalizedText,
    GetPydanticSchema(
        lambda _source, _handler: core_schema.is_instance_schema(
            LocalizedText,
            serialization=core_schema.plain_serializer_function_ser_schema(
                str, return_schema=core_schema.str_schema()
            ),
        )
    ),
    WithJsonSchema({"type": "string"}),
]


class CompiledEntity(BaseModel):
    """The compiled document served by ``GET /api/v1/meta/{entity}`` (§7.5)."""

    model_config = ConfigDict(extra="forbid")

    key: str
    module: str
    table: str
    label: str
    is_child: bool = False
    is_submittable: bool = False
    singleton: bool = False
    naming: dict[str, JsonValue] | None = None
    title_field: str | None = None
    search_fields: list[str] = Field(default_factory=list)
    metadata_version: int
    has_attachments: bool = False
    ledger: LedgerConfig | None = None
    tree: TreeConfig | None = None
    fields: list[CompiledField] = Field(default_factory=list)
    views: dict[str, CompiledView] = Field(default_factory=dict)
    workflow: dict[str, JsonValue] | None = None
    #: Why the tenant's own workflow is invalid (``None``: it is not). The
    #: entity's documents then cannot be submitted, cancelled or moved until
    #: an administrator fixes it; ``workflow`` holds what is still readable,
    #: whose per-state edit rules keep applying (#424).
    #: Served as text; the API puts it into the reader's language.
    workflow_problem: _ServedText | None = None
    #: Steps of the module's workflow that the tenant's own copy lacks, such
    #: as those a newer module version added. They change nothing until an
    #: administrator takes them over in the designer.
    workflow_offers: list[dict[str, JsonValue]] = Field(default_factory=list)
    #: The caller's entity-level rights (``GET /api/v1/meta/{entity}``,
    #: issue #272). Owner-blind role grants mirroring the lifecycle
    #: route gate: the UI hides what the caller cannot do, the server
    #: still enforces record rules, shares and ``if_owner`` per request.
    #: ``None`` on documents compiled without a request context.
    caller_rights: dict[str, bool] | None = None
    #: Fields the caller reads but may not fill in on a new document, by their
    #: level (issue #538); a column of a table field as ``lines.rate``.
    caller_read_only_fields: list[str] | None = None
    #: Where the records of an entity made in the app are; ``None`` for one with
    #: a table of its own. For the statements of the API only.
    source: SkipJsonSchema[RecordSource | None] = Field(default=None, exclude=True)

    @property
    def audit_name(self) -> str:
        """What the audit log calls the entity: its table, or its key when that is shared."""
        return self.table if self.source is None else self.key

    def from_sql(self, alias: str | None = None) -> str:
        """What a statement reads the records ``FROM``, called ``alias`` or like the table."""
        if self.source is not None:
            return self.source.sql(alias)
        schema, _, table = self.table.partition(".")
        return f'"{schema}"."{table}"' + (f' AS "{alias}"' if alias else "")

    @property
    def tree_scope(self) -> TreeScope | None:
        """How filters walk its tree, if it is one."""
        if self.tree is None:
            return None
        return tree_scope_for_table(
            self.table,
            parent=self.tree.parent,
            max_depth=self.tree.max_depth,
            rows=self.source.select if self.source is not None else None,
        )

    def is_selectable(self, field: CompiledField) -> bool:
        """Whether a statement finds the field as a column, for conditions and sorting."""
        if self.source is not None:
            return field.name in self.source.field_names
        return field.storage == "column"


def _coerce_json(value: Any) -> Any:
    """Parse a ``meta`` JSONB value, which arrives as text over asyncpg."""
    if isinstance(value, str):
        return json.loads(value)
    return value


def customization_fingerprint(customizations: Sequence[Mapping[str, Any]]) -> str:
    """Hash the tenant's customization rows for one entity.

    The global metadata version never moves on a tenant customization
    write, so the ETag and the cache key carry this fingerprint next to it.
    The orphan flag joins the hash: flagging or reviving an orphan must
    evict the cached document even though the payload never changes.
    """
    canonical = json.dumps(
        [
            {
                "target": item.get("target"),
                "kind": item.get("kind"),
                "payload": _coerce_json(item.get("payload")),
                "updated_at": str(item.get("updated_at")),
                "is_orphaned": bool(item.get("is_orphaned", False)),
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
    YAML (§7.3). So are ``line_of`` and whether the column is a uuid.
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
            "unique": bool(row.get("unique_field", False)),
            "permlevel": int(row.get("permlevel", 0)),
            "storage": str(row.get("storage", "column")),
            "allow_on_submit": bool(raw.get("allow_on_submit", False))
            or bool(row.get("allow_on_submit", False)),
            "personal_data": bool(row.get("personal_data", False))
            or bool(raw.get("personal_data", False)),
            "server_default": bool(raw.get("server_default", False)),
            "options": _coerce_json(row.get("options")) or {},
            "in_list_view": bool(row["in_list_view"]),
            "in_filter": bool(row["in_filter"]),
        }
        target = raw.get("target")
        if isinstance(target, str) and target:
            merged["target"] = target
        if bool(raw.get("ignore_user_permissions", False)):
            merged["ignore_user_permissions"] = True
        merged["holds_id"] = holds_record_id(raw)
        if raw.get("line_of") is not None:
            merged["line_of"] = raw["line_of"]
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
    for flag in (
        "required",
        "read_only",
        "in_list_view",
        "in_filter",
        "ignore_user_permissions",
        "personal_data",
    ):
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
    # The tenant's help text goes where a module field has its own, so that the
    # form shows and translates both the same way.
    description = payload.get("description")
    if isinstance(description, str) and description.strip():
        definition["options"]["help"] = description
    for key in (
        "required",
        "read_only",
        "in_list_view",
        "in_filter",
        # Whoever adds custom fields (Tenant Admin) may also delete any User
        # Permission, so the opt-out gives away nothing they could not.
        "ignore_user_permissions",
        "personal_data",
        "depends_on",
        "target",
    ):
        if payload.get(key) is not None:
            definition[key] = payload[key]
    # Saving refuses a default that does not fit; one stored before that is left out.
    default = payload.get("default")
    if default is not None and not default_problem(
        field_type, default, select_choices(definition["options"])
    ):
        definition["default"] = default
    return definition


def _needs_value(*, optional: bool, not_null: bool, default: Any) -> bool:
    """Whether an ``optional`` field cannot be emptied (issue #449).

    Optional: writable, not required, and not filled by the server when blank.

    A column that always holds a value has no NULL. If its default is the
    empty value of its type (0, off, no text), emptying stores that. Any
    other default, and no default at all, leaves nothing that means "empty".
    """
    return not_null and optional and (default is None or bool(default))


def _row_columns(document: CompiledEntity) -> list[dict[str, JsonValue]]:
    """The fields of a row entity as the columns of a ``table`` field.

    Shipped inside a parent ``table`` field's ``options.fields`` so the
    frontend can build row schemas without a second metadata fetch (§7.5,
    §17.2). They are those the write path checks a row against, so the grid
    and the server agree about module patches and tenant changes too (issues
    #514, #538). A row's own ``table`` fields are not expanded further.
    """
    columns: list[dict[str, JsonValue]] = []
    # A row type whose file marks the columns of the table gets the tenant's own marked too.
    marked = any(
        (item.options or {}).get("in_grid") is True
        for item in document.fields
        if item.module != _TENANT_MODULE
    )
    for item in document.fields:
        own = item.module == _TENANT_MODULE
        # Rows hold no files, and a row's own tables are not expanded.
        if own and item.type in _NO_COLUMN_TYPES:
            continue
        column: dict[str, JsonValue] = {
            "name": item.name,
            "type": item.type,
            "label": item.label,
            "required": item.required,
            "read_only": item.read_only,
        }
        if own:
            column["custom"] = True
        options = dict(item.options or {})
        if own and marked:
            options["in_grid"] = True
        if options:
            column["options"] = options
        if item.target:
            column["target"] = item.target
        if item.server_default:
            column["server_default"] = True
        if item.default is not None:
            column["default"] = item.default
        if item.needs_value:
            column["needs_value"] = True
        columns.append(column)
    return columns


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


def sql_column_map(document: CompiledEntity) -> dict[str, Any]:
    """Derive the SQL column map from a compiled document (no second source).

    ``columns`` are the real table columns (``storage: column``, excluding
    ``table`` containers and ``computed`` expressions); ``custom`` are the
    JSONB ``custom`` payload fields; ``children`` maps each table field to
    its child entity key. The Pydantic write model reads the same document
    (``apps/api/src/erp_api/models.py``), so the three artifacts can never
    disagree about where a field lives.
    """
    return {
        "columns": [
            field.name
            for field in document.fields
            if field.storage != "custom" and field.type not in ("table", "computed")
        ],
        "custom": [field.name for field in document.fields if field.storage == "custom"],
        "children": {
            field.name: field.target
            for field in document.fields
            if field.type == "table" and field.target is not None
        },
    }


def _append_custom_columns(
    layout: list[dict[str, Any]], custom: Mapping[str, Sequence[str]]
) -> None:
    """Add custom columns to each table of a form that lists its columns.

    A view that lists none shows the columns of the row type, the custom ones
    among them. ``custom`` has the field names per table field. A column the
    view names already, hidden or not, stays where it is.
    """
    for node in layout:
        if not isinstance(node, dict):
            continue
        children = node.get("children")
        if not isinstance(children, list):
            continue
        field = node.get("field")
        if not isinstance(field, dict):
            _append_custom_columns(children, custom)
            continue
        table = str(field.get("field"))
        listed = {
            child["column"].get("field")
            for child in children
            if isinstance(child, dict) and isinstance(child.get("column"), dict)
        }
        if listed:
            children.extend(
                {"column": {"id": f"c_{table}__{name}", "field": name}}
                for name in custom.get(table, ())
                if name not in listed
            )


def _apply_property_overrides(
    working: dict[str, Any],
    customizations: Sequence[Mapping[str, Any]],
    *,
    entity_key: str,
) -> tuple[dict[str, Any], str | None]:
    """Apply tenant ``property_override`` rows; return default and label overrides.

    Each row names a field plus one property, or names no field to retitle
    the entity itself. The payload shape is validated through the kind
    registry first (``validate_customization_payload`` — the same function
    writers call), then field rows run through the module patch engine so
    the §8 tighten-only table applies to tenants too; ``default`` bypasses
    the engine and is recorded for the compile step instead, and
    ``max_length`` maps onto ``options.max_length``. The payload carries
    the layer in its source, so failures name the exact customization.
    """
    layer = "customization:property_override"
    default_overrides: dict[str, Any] = {}
    label_override: str | None = None
    field_names = {str(item["name"]) for item in working["fields"] if isinstance(item, Mapping)}
    for customization in customizations:
        if customization.get("kind") != _PROPERTY_OVERRIDE_KIND:
            continue
        source = f"tenant customization {customization.get('id', '?')} (property_override)"
        try:
            payload = validate_customization_payload(
                "property_override",
                _coerce_json(customization.get("payload")) or {},
                source=source,
            )
        except errors.ValidationError as exc:
            raise MetadataCompileError(str(exc), entity_key=entity_key, layer=layer) from exc
        assert isinstance(payload, Mapping)  # registry returns a mapping for this kind
        prop = str(payload["property"])
        value = payload["value"]
        field_name = payload.get("field")
        if field_name is None:
            label_override = str(value)
            continue
        if str(field_name) not in field_names:
            if bool(customization.get("is_orphaned", False)):
                continue  # flagged by an upgrade: the field it changed is gone
            raise MetadataCompileError(
                f"{source}: unknown field {field_name!r} for {entity_key!r}",
                entity_key=entity_key,
                layer=layer,
            )
        if prop == "default":
            default_overrides[str(field_name)] = value
            continue
        if prop == "max_length":
            modification: dict[str, Any] = {
                "name": str(field_name),
                "options": {"max_length": value},
            }
        else:
            modification = {"name": str(field_name), prop: value}
        try:
            patched = apply_entity_patch(
                working,
                {"modify_fields": [modification]},
                source=source,
            )
        except PatchError as exc:
            raise MetadataCompileError(str(exc), entity_key=entity_key, layer=layer) from exc
        working["fields"] = patched["fields"]
    return default_overrides, label_override


def _apply_view_patch_entries(
    views: dict[str, CompiledView],
    entries: Sequence[tuple[str, str, Any, Any]],
    *,
    entity_key: str,
) -> None:
    """Apply ``(source, layer, target, payload)`` view-patch entries to ``views``.

    ``target`` names the compiled view key; for a mapping payload an inner
    ``target`` wins over the row target. Unknown views and bad operations
    raise :class:`MetadataCompileError` with the entity and layer.
    """
    for source, layer, target, raw_payload in entries:
        payload = _coerce_json(raw_payload) or {}
        candidates: list[str] = []
        if isinstance(payload, Mapping) and payload.get("target") is not None:
            candidates.append(str(payload["target"]))
        if target is not None:
            candidates.append(str(target))
        view = next((item for item in views.values() if item.key in candidates), None)
        if view is None:
            raise MetadataCompileError(
                f"{source}: unknown view "
                f"{(candidates[0] if candidates else None)!r} for {entity_key!r}",
                entity_key=entity_key,
                layer=layer,
            )
        try:
            patched = apply_view_patch(
                {
                    "key": view.key,
                    "view_type": view.view_type,
                    "layout": view.layout,
                },
                payload,
                source=source,
            )
        except PatchError as exc:
            raise MetadataCompileError(str(exc), entity_key=entity_key, layer=layer) from exc
        layout = patched.get("layout")
        if not isinstance(layout, list):
            raise MetadataCompileError(
                f"{source}: patched view has no layout list",
                entity_key=entity_key,
                layer=layer,
            )
        views[view.view_type] = CompiledView(key=view.key, view_type=view.view_type, layout=layout)


def compile_entity_document(
    *,
    entity: Mapping[str, Any],
    fields: Sequence[Mapping[str, Any]],
    entity_patches: Sequence[Mapping[str, Any]],
    customizations: Sequence[Mapping[str, Any]],
    views: Sequence[Mapping[str, Any]],
    version: int,
    child_columns: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    view_patches: Sequence[Mapping[str, Any]] | None = None,
    module_order: Sequence[str] | None = None,
    skip_customization_ids: Sequence[Any] | None = None,
    workflow: Mapping[str, Any] | None = None,
    not_null: Collection[str] = (),
    source: RecordSource | None = None,
) -> CompiledEntity:
    """Compile one entity from raw ``meta`` rows (pure: no I/O).

    ``entity_patches`` are ``meta.patch`` rows (``module`` + ``payload``)
    and must already arrive in module dependency order — storage order is
    sorted by ``get_compiled_entity`` first, and anything else raises
    :class:`MetadataCompileError`, because applying a later module's
    tightening under an earlier one would corrupt the result.
    ``view_patches`` are ``meta.patch`` rows of the ``view_patch`` kind
    for this entity's views, in the same order. ``customizations`` are
    ``meta.customization`` rows, of which the ``custom_field``,
    ``property_override``, ``view_patch`` and ``naming_override`` kinds
    apply here. Rows whose ids are in ``skip_customization_ids`` (orphans
    flagged by ``erp modules upgrade`` / ``erp metadata orphans``) are
    skipped: they stay stored and are reported, never applied and never
    crashing the compile. Raises :class:`errors.NotFound` when the entity
    row is missing or inactive, and :class:`MetadataCompileError` (an
    :class:`errors.ValidationError` carrying the entity key and layer)
    for every other layer failure.
    """
    if not entity or not bool(entity.get("is_active", False)):
        raise errors.NotFound(
            f"Unknown entity {entity.get('key', '?')!r}",
            code="not_found",
            params={"entity": str(entity.get("key", "?"))},
        )
    entity_key = str(entity["key"])
    skipped = {str(item) for item in (skip_customization_ids or ())}
    customizations = [item for item in customizations if str(item.get("id", "?")) not in skipped]
    for item in customizations:
        kind = item.get("kind")
        if kind not in CUSTOMIZATION_KINDS:
            raise MetadataCompileError(
                f"tenant customization {item.get('id', '?')}: unknown customization "
                f"kind {kind!r}; expected one of {sorted(CUSTOMIZATION_KINDS)}",
                entity_key=entity_key,
                layer="customization",
            )
        if kind in (_PERMISSION_RULE_KIND, _RECORD_RULE_KIND):
            try:
                validate_customization_payload(
                    str(kind),
                    _coerce_json(item.get("payload")) or {},
                    source=f"tenant customization {item.get('id', '?')} ({kind})",
                )
            except errors.ValidationError as exc:
                raise MetadataCompileError(
                    str(exc), entity_key=entity_key, layer=f"customization:{kind}"
                ) from exc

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
    patch_modules = [str(patch.get("module", "?")) for patch in entity_patches]
    order = resolve_patch_order(patch_modules, module_order=module_order, entity_key=entity_key)
    check_patch_sequence(patch_modules, entity_key=entity_key, module_order=order)
    for patch, module in zip(entity_patches, patch_modules, strict=True):
        payload = _coerce_json(patch.get("payload")) or {}
        try:
            working = apply_entity_patch(
                working,
                payload,
                source=f"module:{module}",
            )
        except PatchError as exc:
            raise MetadataCompileError(
                str(exc), entity_key=entity_key, layer=f"module-patch:{module}"
            ) from exc
        added = payload.get("add_fields", []) if isinstance(payload, Mapping) else []
        for item in added:
            if isinstance(item, Mapping) and isinstance(item.get("name"), str):
                owners.setdefault(str(item["name"]), module)
                storages.setdefault(str(item["name"]), "column")

    tenant_adds: list[dict[str, Any]] = []
    for customization in customizations:
        if customization.get("kind") != _CUSTOM_FIELD_KIND:
            continue
        origin = f"tenant customization {customization.get('id', '?')}"
        try:
            definition_entry = _validate_custom_field(
                _coerce_json(customization.get("payload")) or {}, source=origin
            )
        except errors.ValidationError as exc:
            raise MetadataCompileError(
                str(exc), entity_key=entity_key, layer="customization:custom_field"
            ) from exc
        if definition_entry["name"] in {field["name"] for field in working["fields"]}:
            raise MetadataCompileError(
                f"{origin}: custom_field {definition_entry['name']!r} "
                f"already exists on {entity_key!r}",
                entity_key=entity_key,
                layer="customization:custom_field",
            )
        tenant_adds.append(definition_entry)
    if tenant_adds:
        working = apply_entity_patch(
            working, {"add_fields": tenant_adds}, source=f"tenant:{entity_key}"
        )
        for item in tenant_adds:
            owners[item["name"]] = _TENANT_MODULE
            storages[item["name"]] = "custom"

    default_overrides, label_override = _apply_property_overrides(
        working, customizations, entity_key=entity_key
    )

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
    defaults: dict[str, Any] = {}
    for item in working["fields"]:
        name = str(item["name"])
        # A field that a module or the tenant adds has no row of its own.
        own = row_by_name.get(name)
        default = item.get("default") if own is None else _coerce_json(own.get("default_val"))
        defaults[name] = default_overrides.get(name, default)
    compiled_fields = [
        CompiledField(
            name=str(item["name"]),
            type=str(item["type"]),
            label=str(item.get("label") or item["name"]),
            storage=storages.get(str(item["name"]), "column"),
            module=owners.get(str(item["name"]), str(entity["module"])),
            required=bool(item.get("required", False)),
            read_only=bool(item.get("read_only", False)),
            unique=bool(
                item.get(
                    "unique",
                    row_by_name.get(str(item["name"]), {}).get("unique_field", False),
                )
            ),
            default=defaults[str(item["name"])],
            options=_coerce_json(item.get("options")) or None,
            target=item.get("target") if isinstance(item.get("target"), str) else None,
            ignore_user_permissions=bool(item.get("ignore_user_permissions", False)),
            depends_on=row_by_name.get(str(item["name"]), {}).get("depends_on"),
            permlevel=int(
                item.get(
                    "permlevel",
                    row_by_name.get(str(item["name"]), {}).get("permlevel", 0),
                )
            ),
            allow_on_submit=bool(item.get("allow_on_submit", False)),
            personal_data=bool(item.get("personal_data", False)),
            server_default=bool(item.get("server_default", False)),
            needs_value=_needs_value(
                optional=not (
                    item.get("required") or item.get("read_only") or item.get("server_default")
                ),
                not_null=str(item["name"]) in not_null,
                default=defaults[str(item["name"])],
            ),
            not_null=str(item["name"]) in not_null,
            in_list_view=bool(item.get("in_list_view", False)),
            in_filter=bool(item.get("in_filter", False)),
            holds_id=bool(item.get("holds_id", False)),
            line_of=item.get("line_of"),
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
    custom_columns: dict[str, list[str]] = {}
    for item in working["fields"]:
        target = str(item.get("target"))
        if item.get("type") == "table" and child_columns and target in child_columns:
            custom_columns[str(item["name"])] = [
                str(column["name"]) for column in child_columns[target] if column.get("custom")
            ]
    # Before the patches, so that they can place or hide a custom column.
    _append_custom_columns(stored_views["form"].layout, custom_columns)
    # Module view patches retarget the effective layouts (stored or
    # synthesized) in dependency order; tenant view patches run last so a
    # tenant can rearrange anything above, including injected nodes.
    if view_patches:
        _apply_view_patch_entries(
            stored_views,
            [
                (
                    f"module:{patch.get('module', '?')} view_patch",
                    f"module-patch:{patch.get('module', '?')}",
                    patch.get("target"),
                    patch.get("payload"),
                )
                for patch in view_patches
            ],
            entity_key=entity_key,
        )
    tenant_view_entries = [
        (
            f"tenant customization {customization.get('id', '?')} (view_patch)",
            "customization:view_patch",
            customization.get("target"),
            customization.get("payload"),
        )
        for customization in customizations
        if customization.get("kind") == _VIEW_PATCH_CUSTOMIZATION_KIND
    ]
    if tenant_view_entries:
        _apply_view_patch_entries(stored_views, tenant_view_entries, entity_key=entity_key)
    # And after them, for a column list that a patch wrote without the new field.
    _append_custom_columns(stored_views["form"].layout, custom_columns)

    singleton = bool(entity.get("is_singleton", False))
    if singleton and bool(entity.get("is_child", False)):
        raise MetadataCompileError(
            f"singleton entity {entity_key!r} cannot be a child entity",
            entity_key=entity_key,
            layer="entity",
        )
    if bool(entity.get("is_child", False)):
        files = [field.name for field in compiled_fields if field.type in FILE_FIELD_TYPES]
        if files:
            raise MetadataCompileError(
                f"child entity {entity_key!r} cannot have attachment or image fields"
                f" ({', '.join(files)}): files belong to a document, not to one of its rows",
                entity_key=entity_key,
                layer="entity",
            )
    field_names = {field.name for field in compiled_fields}
    ledger = _compile_ledger(
        definition.get("ledger") if isinstance(definition, Mapping) else None,
        compiled_fields,
        entity,
        entity_key=entity_key,
    )
    tree = _compile_tree(
        definition.get("tree") if isinstance(definition, Mapping) else None,
        compiled_fields,
        entity,
        entity_key=entity_key,
    )
    try:
        naming = (
            _compile_singleton_naming(
                entity.get("naming_rule"),
                customizations,
                entity_key=entity_key,
            )
            if singleton
            else _compile_naming(
                entity.get("naming_rule"),
                customizations,
                entity_key=entity_key,
                field_names=field_names,
            )
        )
    except errors.ValidationError as exc:
        raise MetadataCompileError(str(exc), entity_key=entity_key, layer="naming") from exc
    search_fields = entity.get("search_fields") or []
    has_attachments = (
        bool(definition.get("attachments", False)) if isinstance(definition, Mapping) else False
    )
    compiled_workflow, workflow_problem, workflow_offers = _compile_workflow(
        workflow,
        customizations,
        entity_key=entity_key,
        field_names=field_names,
        submittable=bool(entity.get("is_submittable", False)),
    )
    # Every entity table is audited; an entity another replica installed
    # at runtime is audited here from its first compile on.
    if "." in str(entity["table_name"]):
        audit_table(str(entity["table_name"]))
    return CompiledEntity(
        key=entity_key,
        module=str(entity["module"]),
        is_child=bool(entity.get("is_child", False)),
        table=str(entity["table_name"]),
        label=label_override or str(entity["label"]),
        is_submittable=bool(entity.get("is_submittable", False)),
        singleton=singleton,
        naming=naming if isinstance(naming, dict) else None,
        title_field=entity.get("title_field")
        if isinstance(entity.get("title_field"), str)
        else None,
        search_fields=[str(item) for item in search_fields],
        metadata_version=version,
        has_attachments=has_attachments,
        ledger=ledger,
        tree=tree,
        fields=compiled_fields,
        views=stored_views,
        workflow=compiled_workflow,
        workflow_problem=workflow_problem,
        workflow_offers=workflow_offers,
        source=source,
    )


type _CacheKey = tuple[str, str, int, str]
"""``(tenant_id, entity_key, metadata_version, customization_fingerprint)``."""

_cache: WeightedCache[_CacheKey, tuple[CompiledEntity, str]] = WeightedCache(_CACHE_WEIGHT)
_pending_lock = threading.Lock()


def invalidate_cached_entity(*, tenant_id: str, entity_key: str) -> int:
    """Evict every cached document for one tenant and entity; returns evicted count."""
    return _cache.drop_where(lambda key: key[0] == tenant_id and key[1] == entity_key)


def invalidate_all_cached() -> int:
    """Evict the whole compiled cache (reconnects, global changes)."""
    from erp_core.modules.features import invalidate_feature_cache

    evicted = _cache.clear()
    # Entity tables may have come or changed kind: reload the catalog hooks.
    mark_catalog_hooks_stale()
    # Availability depends on modules and configuration (§9.12): the same
    # NOTIFY that evicts compiled metadata refreshes feature verdicts.
    invalidate_feature_cache()
    return evicted


def _check_series_fields(rule: NamingRule, *, source: str, field_names: set[str]) -> None:
    """Reject ``{field}`` references to fields the entity does not have."""
    for name in rule.pattern.field_names:
        if name not in field_names:
            raise errors.ValidationError(
                f"{source}: unknown field {name!r} in naming series "
                f"{rule.series!r}; the series may only reference the entity's own fields"
            )


def _compile_singleton_naming(
    raw: Any,
    customizations: Sequence[Mapping[str, Any]],
    *,
    entity_key: str,
) -> dict[str, Any] | None:
    """Resolve the compiled ``naming`` rule of a singleton entity (issue #37).

    The document name is fixed per tenant, so the base series must be a
    fixed literal (no counter, date part or ``{field}`` reference) and a
    ``naming_override`` customization is rejected: the name never varies.
    Returns ``None`` when the entity declares no naming (the engine then
    names the document after the entity key).
    """
    for customization in customizations:
        if customization.get("kind") == _NAMING_OVERRIDE_KIND:
            raise errors.ValidationError(
                f"singleton entity {entity_key!r} must use a fixed naming series:"
                " 'naming_override' customizations are not allowed"
            )
    if raw is None:
        return None
    rule = _coerce_json(raw)
    if not isinstance(rule, Mapping) or not isinstance(rule.get("series"), str):
        raise errors.ValidationError(
            f"singleton entity {entity_key!r} naming: 'naming.series' must be a non-empty string"
        )
    series = rule["series"]
    if not series.strip():
        raise errors.ValidationError(
            f"singleton entity {entity_key!r} naming: 'naming.series' must be a non-empty string"
        )
    if not is_fixed_series(series):
        raise errors.ValidationError(
            f"singleton entity {entity_key!r} must use a fixed naming series"
            f" (literal text only, no counter, date part or field reference): {series!r}"
        )
    return {"series": series, "gap_free": False}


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


#: Ledger amount field types: the balance cache sums numerics (issue #46).
_LEDGER_AMOUNT_TYPES: Final = frozenset({"int", "decimal", "currency", "percent", "quantity"})

#: Ledger dimensions need a stored column to group and index on.
_LEDGER_NON_DIMENSION_TYPES: Final = frozenset({"table", "computed"})


def _compile_ledger(
    raw: Any,
    fields: Sequence[CompiledField],
    entity: Mapping[str, Any],
    *,
    entity_key: str,
) -> LedgerConfig | None:
    """Compile the ``ledger`` block from the entity definition (issue #46).

    ``None`` when the entity declares no ledger. Otherwise dimensions and
    amounts must resolve to final column fields (amounts numeric), no
    field may serve as both, and a ledger is never submittable, a
    singleton, or a child table. Row catalogs written by hand (or a patch
    that drops a dimension) fail here with the entity and layer instead
    of corrupting postings later.
    """
    if raw is None:
        return None
    layer = "ledger"
    if not isinstance(raw, Mapping):
        raise MetadataCompileError(
            f"ledger block of {entity_key!r} must be a mapping",
            entity_key=entity_key,
            layer=layer,
        )
    for lifecycle in ("is_submittable", "is_singleton", "is_child"):
        if bool(entity.get(lifecycle, False)):
            raise MetadataCompileError(
                f"ledger entity {entity_key!r} cannot set {lifecycle}: ledger rows"
                " are append-only entries written by the posting service",
                entity_key=entity_key,
                layer=layer,
            )
    by_name = {field.name: field for field in fields}
    dimensions = raw.get("dimensions")
    amounts = raw.get("amounts")
    for key, value in (("dimensions", dimensions), ("amounts", amounts)):
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(name, str) or not name for name in value)
        ):
            raise MetadataCompileError(
                f"ledger.{key} of {entity_key!r} must be a non-empty list of field names",
                entity_key=entity_key,
                layer=layer,
            )
    assert isinstance(dimensions, list)
    assert isinstance(amounts, list)
    personal = sorted(
        {str(name) for name in (*dimensions, *amounts)}
        & {fld.name for fld in fields if fld.personal_data}
    )
    if personal:
        raise MetadataCompileError(
            f"ledger field(s) {', '.join(personal)} of {entity_key!r} are flagged"
            " personal_data: the anonymization trigger exception never opens"
            " ledger fields, so a flagged ledger field could never be"
            " anonymized",
            entity_key=entity_key,
            layer=layer,
        )
    overlap = sorted(set(dimensions) & set(amounts))
    if overlap:
        raise MetadataCompileError(
            f"ledger field(s) {', '.join(overlap)} of {entity_key!r} cannot be"
            " both a dimension and an amount",
            entity_key=entity_key,
            layer=layer,
        )
    for name in dimensions:
        field = by_name.get(str(name))
        if field is None:
            raise MetadataCompileError(
                f"ledger dimension {name!r} of {entity_key!r} is not a field",
                entity_key=entity_key,
                layer=layer,
            )
        if field.type in _LEDGER_NON_DIMENSION_TYPES or field.storage != "column":
            raise MetadataCompileError(
                f"ledger dimension {name!r} of {entity_key!r} must be a stored column field",
                entity_key=entity_key,
                layer=layer,
            )
    for name in amounts:
        field = by_name.get(str(name))
        if field is None:
            raise MetadataCompileError(
                f"ledger amount {name!r} of {entity_key!r} is not a field",
                entity_key=entity_key,
                layer=layer,
            )
        if field.type not in _LEDGER_AMOUNT_TYPES or field.storage != "column":
            raise MetadataCompileError(
                f"ledger amount {name!r} of {entity_key!r} must be a numeric"
                f" column field (one of {sorted(_LEDGER_AMOUNT_TYPES)})",
                entity_key=entity_key,
                layer=layer,
            )
    allow_negative = raw.get("allow_negative", False)
    if type(allow_negative) is not bool:
        raise MetadataCompileError(
            f"ledger.allow_negative of {entity_key!r} must be true or false",
            entity_key=entity_key,
            layer=layer,
        )
    return LedgerConfig(
        dimensions=[str(name) for name in dimensions],
        amounts=[str(name) for name in amounts],
        allow_negative=allow_negative,
    )


def _compile_tree(
    raw: Any,
    fields: Sequence[CompiledField],
    entity: Mapping[str, Any],
    *,
    entity_key: str,
) -> TreeConfig | None:
    """Compile the ``tree`` block from the entity definition (issue #263).

    ``None`` when the entity declares no tree. Otherwise the parent must
    resolve to a final ``link`` column field whose target is the entity
    itself, and the depth must stay in range; a tree is never a child
    table or a singleton. Row catalogs written by hand (or a patch that
    drops or retargets the parent) fail here with the entity and layer
    instead of corrupting tree reads later.
    """
    if raw is None:
        return None
    layer = "tree"
    if not isinstance(raw, Mapping):
        raise MetadataCompileError(
            f"tree block of {entity_key!r} must be a mapping",
            entity_key=entity_key,
            layer=layer,
        )
    for lifecycle in ("is_child", "is_singleton"):
        if bool(entity.get(lifecycle, False)):
            raise MetadataCompileError(
                f"tree entity {entity_key!r} cannot set {lifecycle}:"
                " hierarchical data needs one row per node",
                entity_key=entity_key,
                layer=layer,
            )
    parent = raw.get("parent")
    if not isinstance(parent, str) or not parent:
        raise MetadataCompileError(
            f"tree.parent of {entity_key!r} must be a non-empty field name",
            entity_key=entity_key,
            layer=layer,
        )
    by_name = {field.name: field for field in fields}
    declared = by_name.get(parent)
    if declared is None:
        raise MetadataCompileError(
            f"tree parent {parent!r} of {entity_key!r} is not a field",
            entity_key=entity_key,
            layer=layer,
        )
    # Entities made in the app keep every field in ``custom``, and a copy of links.
    stored = "custom" if is_custom(entity_key) else "column"
    if declared.type != "link" or declared.storage != stored:
        raise MetadataCompileError(
            f"tree parent {parent!r} of {entity_key!r} must be a stored"
            " link (column) field to the entity itself",
            entity_key=entity_key,
            layer=layer,
        )
    if declared.target != entity_key:
        raise MetadataCompileError(
            f"tree parent {parent!r} of {entity_key!r} must link to the"
            f" entity itself, got {declared.target!r}",
            entity_key=entity_key,
            layer=layer,
        )
    max_depth = raw.get("max_depth", 32)
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not 1 <= max_depth <= 1000:
        raise MetadataCompileError(
            f"tree.max_depth of {entity_key!r} must be an integer 1..1000",
            entity_key=entity_key,
            layer=layer,
        )
    return TreeConfig(parent=parent, max_depth=max_depth)


def _compile_workflow(
    module_workflow: Mapping[str, Any] | None,
    customizations: Sequence[Mapping[str, Any]],
    *,
    entity_key: str,
    field_names: set[str],
    submittable: bool,
) -> tuple[dict[str, Any] | None, LocalizedText | None, list[dict[str, Any]]]:
    """The effective workflow, what is wrong with it, and the module steps it lacks.

    The module row (``meta.workflow``) is validated like any module YAML and
    fails the compile when it is invalid. The tenant's latest ``workflow``
    customization replaces it outright (validated with the same rules plus
    the permission ceiling, §8). An invalid one must never fall away, or its
    approvals would (#424): the entity keeps it with the problem, and every
    move of its documents is refused until an administrator fixes it.
    """
    from erp_core.metadata.workflows import (
        InvalidWorkflow,
        check_tenant_workflow,
        normalize_workflow,
        offered_steps,
        salvage_workflow,
        unknown_locked_field,
    )

    base: dict[str, Any] | None = None
    raw_definition = _coerce_json(module_workflow.get("definition")) if module_workflow else None
    if module_workflow is not None and isinstance(raw_definition, Mapping) and raw_definition:
        try:
            base = normalize_workflow(
                {**dict(raw_definition), "entity": entity_key},
                source=f"module:{module_workflow.get('module', '?')} workflow",
            )
        except errors.ValidationError as exc:
            raise MetadataCompileError(str(exc), entity_key=entity_key, layer="workflow") from exc
    overrides = [item for item in customizations if item.get("kind") == _WORKFLOW_KIND]
    if not overrides:
        if base is not None:
            unknown = unknown_locked_field(base, field_names)
            if unknown is not None:
                raise MetadataCompileError(unknown.text(), entity_key=entity_key, layer="workflow")
        return base, None, []
    payload = _coerce_json(overrides[-1].get("payload")) or {}
    problem = None
    try:
        effective = check_tenant_workflow(
            payload,
            entity_key=entity_key,
            base=base,
            field_names=field_names,
            submittable=submittable,
            source=f"the tenant's workflow on {entity_key!r}",
        )
    except errors.ValidationError as exc:
        problem = exc.problem if isinstance(exc, InvalidWorkflow) else LocalizedText(str(exc))
        try:
            effective = normalize_workflow(payload, source=entity_key)
        except errors.ValidationError:
            effective = salvage_workflow(payload, name=f"{entity_key} workflow")
    return effective, problem, offered_steps(base, effective)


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


async def _fetch_not_null_columns(
    connection: EngineConnection, tables: Iterable[str]
) -> dict[str, frozenset[str]]:
    """The columns that always hold a value, per ``schema.table``."""
    columns: dict[str, set[str]] = {}
    for row in await connection.fetch(
        "select t.name as table_name, a.attname as column_name"
        " from unnest($1::text[]) as t(name)"
        " join pg_attribute a on a.attrelid = to_regclass(t.name)"
        " where a.attnum > 0 and not a.attisdropped and a.attnotnull",
        sorted(set(tables)),
    ):
        columns.setdefault(str(row["table_name"]), set()).add(str(row["column_name"]))
    return {table: frozenset(names) for table, names in columns.items()}


async def _fetch_child_columns(
    connection: EngineConnection,
    *,
    entity: Mapping[str, Any],
    entity_patches: Sequence[Mapping[str, Any]],
    customizations: Sequence[Mapping[str, Any]],
    row_type_rows: Sequence[Mapping[str, Any]] = (),
    made: Mapping[str, CustomEntity] | None = None,
    enabled_modules: Collection[str] = (),
    module_order: Sequence[str] | None = None,
    version: int = 0,
) -> dict[str, list[dict[str, JsonValue]]]:
    """Load simplified row columns for every ``table`` target of one entity.

    ``row_type_rows`` are the tenant's custom fields and field overrides on
    those targets, ``made`` the row types among them that the company made itself.

    Targets are collected from the base definition, module patches and
    tenant custom fields, then compiled like any entity. Unknown or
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
    children = {
        str(row["key"]): _row_dict(row)
        for row in await connection.fetch(
            f"{_SELECT_ENTITIES} where key = any($1) and is_active", sorted(targets)
        )
    }
    keys = sorted(children)
    not_null = await _fetch_not_null_columns(
        connection, [str(child["table_name"]) for child in children.values()]
    )
    fields = await _fetch_field_rows(connection, keys)
    patches = await _fetch_entity_patches(connection, keys, enabled_modules)
    for key, child_entity in (made or {}).items():
        # Its table is shared, so the columns there say nothing about its fields.
        children[key], fields[key] = _made_rows(child_entity)
        patches[key] = []
    columns: dict[str, list[dict[str, JsonValue]]] = {}
    for key, child in children.items():
        order = resolve_patch_order(
            [str(patch["module"]) for patch in patches[key]],
            module_order=module_order,
            entity_key=key,
        )
        document = compile_entity_document(
            entity=child,
            fields=_in_file_order(child, fields[key]),
            entity_patches=sorted(
                patches[key],
                key=lambda patch: (order.index(str(patch["module"])), str(patch["id"])),
            ),
            customizations=[row for row in row_type_rows if row.get("target") == key],
            views=[],
            version=version,
            module_order=order,
            not_null=not_null.get(str(child["table_name"]), frozenset()),
        )
        columns[key] = _row_columns(document)
    return columns


def _in_file_order(
    entity: Mapping[str, Any], field_rows: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """Field rows as the entity file lists them: the order a person fills them in (#414)."""
    definition = _coerce_json(entity.get("definition")) or {}
    names = [item.get("name") for item in definition.get("fields", [])]
    position = {name: index for index, name in enumerate(names)}
    return sorted(field_rows, key=lambda row: position.get(row["fieldname"], len(position)))


_SELECT_ENTITIES: Final = (
    "select key, module, table_name, label, is_child, is_submittable, is_singleton,"
    " naming_rule, title_field, search_fields, track_changes, definition, is_active"
    " from meta.entity"
)


async def _fetch_field_rows(
    connection: EngineConnection, entity_keys: Sequence[str]
) -> dict[str, list[dict[str, Any]]]:
    """The active field rows of these entities, by entity key."""
    fields: dict[str, list[dict[str, Any]]] = {key: [] for key in entity_keys}
    for row in await connection.fetch(
        "select entity_key, fieldname, module, fieldtype, label, storage, options,"
        " required, read_only, unique_field, default_val, depends_on, permlevel,"
        " allow_on_submit, personal_data, in_list_view, in_filter from meta.field"
        " where entity_key = any($1) and is_active order by created_at, fieldname",
        list(entity_keys),
    ):
        fields[str(row["entity_key"])].append(_row_dict(row))
    return fields


async def _fetch_entity_patches(
    connection: EngineConnection, entity_keys: Sequence[str], enabled_modules: Collection[str]
) -> dict[str, list[dict[str, Any]]]:
    """What the modules a tenant has enabled change on these entities, by entity key."""
    patches: dict[str, list[dict[str, Any]]] = {key: [] for key in entity_keys}
    for row in await connection.fetch(
        "select id, module, target, payload, created_at from meta.patch"
        " where target = any($1) and kind = $2 and is_active order by created_at, id",
        list(entity_keys),
        _ENTITY_PATCH_KIND,
    ):
        if str(row["module"]) in enabled_modules:
            patches[str(row["target"])].append(_row_dict(row))
    return patches


async def enabled_patch_modules(connection: EngineConnection, *, tenant_id: UUID) -> set[str]:
    """Return the modules whose patches apply for one tenant.

    Exactly the tenant's ``meta.tenant_module`` ``enabled`` rows, plus the
    kernel (``core``), which always applies (§9.11). A tenant with no rows
    gets the kernel only (strict, like navigation and the module routes in
    ``apps/api/src/erp_api/navigation.py``: one enablement contract for
    routes, menus and patches; a tenant never gets a module it did not enable).
    """
    from erp_core.kernel import KERNEL_NAME

    enabled = {
        str(row["module"])
        for row in await connection.fetch(
            "select module from meta.tenant_module where tenant_id = $1 and state = 'enabled'",
            tenant_id,
        )
    }
    return (enabled - {KERNEL_NAME}) | {KERNEL_NAME}


async def _fetch_customization_rows(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str,
    row_types: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Read one entity's customization rows, and those of its row types' fields.

    ``row_types`` are those of an entity made in the app, which is not in ``meta.entity``.
    """
    # View-targeted rows (``view_patch`` on ``"<entity>.<view>"``) belong to
    # this entity too (longest-prefix rule, like the ``meta_changed``
    # trigger in migration ``0021``); an exact match alone would silently
    # drop every view patch stored against its view key.
    records = await connection.fetch(
        "select id, target, kind, payload, updated_at, is_orphaned, orphan_reason"
        " from meta.customization"
        " where tenant_id = $2 and (target = $1 or target like $1 || '.%'"
        " or (kind = any($3) and target = any($4::text[]))"
        " or (kind = any($3) and target in ("
        "select f ->> 'target' from meta.entity e,"
        " jsonb_path_query(e.definition, '$.fields[*]') f"
        " where e.key = $1 and f ->> 'type' = 'table'"
        " union select f ->> 'target' from meta.patch p,"
        " jsonb_path_query(p.payload, '$.add_fields[*]') f"
        " where p.target = $1 and f ->> 'type' = 'table')))"
        # Rows of one transaction, such as a config apply, have the same time.
        " order by created_at, id",
        entity_key,
        tenant_id,
        list(_ROW_TYPE_KINDS),
        sorted(row_types),
    )
    return [_row_dict(row) for row in records]


async def _tables_by_row_type(connection: EngineConnection) -> dict[str, set[str]]:
    """Per row type, the entities with a table of it: by their definition or a module patch."""
    with_table: dict[str, set[str]] = {}
    for entity, row_type in await connection.fetch(
        "select e.key, f ->> 'target' from meta.entity e,"
        " jsonb_path_query(e.definition, '$.fields[*]') f where f ->> 'type' = 'table'"
        " union select p.target, f ->> 'target' from meta.patch p,"
        " jsonb_path_query(p.payload, '$.add_fields[*]') f where f ->> 'type' = 'table'"
    ):
        with_table.setdefault(row_type, set()).add(entity)
    return with_table


async def documents_with_rows_of(connection: EngineConnection, row_type: str) -> list[str]:
    """The entities whose tables take their columns from ``row_type``."""
    return sorted((await _tables_by_row_type(connection)).get(row_type, ()))


async def _fetch_tenant_customization_rows(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_keys: Collection[str],
    made: Mapping[str, CustomEntity],
) -> dict[str, list[dict[str, Any]]]:
    """The rows of :func:`_fetch_customization_rows` for many entities at once."""
    records = await connection.fetch(
        "select id, target, kind, payload, updated_at, is_orphaned, orphan_reason"
        " from meta.customization where tenant_id = $1 order by created_at, id",
        tenant_id,
    )
    with_table: dict[str, set[str]] = {}
    if any(record["kind"] in _ROW_TYPE_KINDS for record in records):
        with_table = await _tables_by_row_type(connection)
        for parent in made.values():
            for row_type in parent.child_fields.values():
                with_table.setdefault(row_type, set()).add(parent.key)
    found: dict[str, list[dict[str, Any]]] = {key: [] for key in entity_keys}
    for record in records:
        row = _row_dict(record)
        parts = str(row["target"]).split(".")
        keys = {".".join(parts[:length]) for length in range(1, len(parts) + 1)}
        if row["kind"] in _ROW_TYPE_KINDS:
            keys |= with_table.get(row["target"], set())
        for key in keys & found.keys():
            found[key].append(row)
    return found


async def get_compiled_entity(
    tx: EngineTransaction,
    *,
    tenant_id: UUID,
    entity_key: str,
    module_order: Sequence[str] | None = None,
    skip_customization_ids: Sequence[Any] | None = None,
) -> tuple[CompiledEntity, str]:
    """Compile (or reuse the cached) document for one tenant and entity.

    The tenant's customization rows are read first: their fingerprint joins
    the global metadata version in the cache key and the ETag, so a tenant
    customization write is visible on the next read even though it never
    bumps the version. Module patches are filtered to the tenant's enabled
    modules and sorted into dependency order before compilation, so stored
    row order can never corrupt the layers. Rows flagged orphaned by
    ``erp modules upgrade`` (migration ``0022``) are skipped with a
    recorded warning: they stay stored, are never applied, and never crash
    the compile. The kinds that protect documents are the exception: a
    ``workflow`` row is always compiled, and an invalid one blocks its
    documents (``workflow_problem``); a ``property_override`` is skipped
    only while its field is really gone. Raises :class:`errors.NotFound` for unknown entities and
    :class:`MetadataCompileError` for any other layer failure.
    """
    connection = tx.connection
    made = await _made_with_rows(connection, tenant_id=tenant_id, entity_key=entity_key)
    own = made.get(entity_key)
    return await _compiled_with(
        connection,
        tenant_id=tenant_id,
        entity_key=entity_key,
        version=await _fetch_version(connection),
        customization_rows=await _fetch_customization_rows(
            connection,
            tenant_id=tenant_id,
            entity_key=entity_key,
            row_types=own.child_fields.values() if own else (),
        ),
        made=made,
        module_order=module_order,
        skip_customization_ids=skip_customization_ids,
    )


async def get_compiled_entities(
    tx: EngineTransaction, *, tenant_id: UUID, entity_keys: Collection[str]
) -> dict[str, CompiledEntity]:
    """The compiled documents of many entities, with two queries for all cached ones.

    Only an entity that changed since it was last asked for is compiled anew,
    with the queries that takes.
    """
    connection = tx.connection
    version = await _fetch_version(connection)
    made = (
        await applied_entities(connection, tenant_id=tenant_id)
        if any(is_custom(key) for key in entity_keys)
        else {}
    )
    rows = await _fetch_tenant_customization_rows(
        connection, tenant_id=tenant_id, entity_keys=entity_keys, made=made
    )
    compiled: dict[str, CompiledEntity] = {}
    for key in entity_keys:
        compiled[key], _ = await _compiled_with(
            connection,
            tenant_id=tenant_id,
            entity_key=key,
            version=version,
            customization_rows=rows[key],
            made=made,
        )
    return compiled


async def _made_with_rows(
    connection: EngineConnection, *, tenant_id: UUID, entity_key: str
) -> dict[str, CustomEntity]:
    """The entity made in the app and the entities of its rows; empty for a shipped one."""
    if not is_custom(entity_key):
        return {}
    entity = await applied_entity(connection, tenant_id=tenant_id, key=entity_key)
    if entity is None:
        return {}
    rows = await applied_entities(
        connection, tenant_id=tenant_id, keys=entity.child_fields.values()
    )
    return {entity_key: entity, **rows}


def _made_rows(entity: CustomEntity) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """What ``meta.entity`` and ``meta.field`` would hold of an entity made in the app.

    Every value is in ``custom``; the copies beside it are the business of
    :class:`~erp_core.custom_entities.source.RecordSource`.
    """
    data = dict(entity.definition)
    entity_row, field_rows = entity_rows(NAMESPACE, data)
    return {**asdict(entity_row), "is_active": True}, [
        {**asdict(row), "storage": "virtual" if row.fieldtype in UNSTORED_TYPES else "custom"}
        for row in field_rows
    ]


async def _compiled_with(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str,
    version: int,
    customization_rows: list[dict[str, Any]],
    made: Mapping[str, CustomEntity],
    module_order: Sequence[str] | None = None,
    skip_customization_ids: Sequence[Any] | None = None,
) -> tuple[CompiledEntity, str]:
    """:func:`get_compiled_entity` from the version and rows the cache depends on."""
    skipped = {str(item) for item in (skip_customization_ids or ())}
    live_rows: list[dict[str, Any]] = []
    for row in customization_rows:
        row_id = str(row.get("id", "?"))
        # What protects a document is never skipped on the flag alone (#424):
        # a workflow is judged again and blocks its documents when invalid,
        # and a field override applies whenever its field exists (a module
        # that was off during an upgrade may be on again).
        orphaned = bool(row.get("is_orphaned", False)) and row.get("kind") not in (
            _WORKFLOW_KIND,
            _PROPERTY_OVERRIDE_KIND,
        )
        if row_id in skipped or orphaned:
            logger.warning(
                "skipping orphaned customization %s (%s) for tenant %s: %s",
                row_id,
                row.get("kind"),
                tenant_id,
                row.get("orphan_reason") or "target no longer exists",
            )
            continue
        live_rows.append(row)
    own_entity = made.get(entity_key)
    if own_entity is None and is_custom(entity_key):
        raise _unknown_entity(entity_key)
    fingerprint = customization_fingerprint(live_rows)
    row_entities: dict[str, CustomEntity] = {}
    if own_entity is not None:
        row_types = own_entity.child_fields.values()
        row_entities = {key: made[key] for key in row_types if key in made}
        fingerprint = _with_stamps(fingerprint, [own_entity, *row_entities.values()])
    customization_rows = []
    row_type_rows: list[dict[str, Any]] = []
    for row in live_rows:
        own = str(row["target"]) == entity_key or str(row["target"]).startswith(f"{entity_key}.")
        (customization_rows if own else row_type_rows).append(row)
    cache_key: _CacheKey = (str(tenant_id), entity_key, version, fingerprint)
    if (cached := _cache.get(cache_key)) is not None:
        return cached

    if own_entity is not None:
        document = await _compiled_custom_entity(
            connection,
            own_entity,
            row_entities,
            customizations=customization_rows,
            row_type_rows=row_type_rows,
            version=version,
        )
        return _remember(cache_key, document)

    entity_row = await connection.fetchrow(f"{_SELECT_ENTITIES} where key = $1", entity_key)
    if entity_row is None:
        raise _unknown_entity(entity_key)
    field_rows = (await _fetch_field_rows(connection, [entity_key]))[entity_key]
    enabled_modules = await enabled_patch_modules(connection, tenant_id=tenant_id)
    patch_rows = (await _fetch_entity_patches(connection, [entity_key], enabled_modules))[
        entity_key
    ]
    view_patch_rows = [
        _row_dict(row)
        for row in await connection.fetch(
            "select id, module, target, payload, created_at from meta.patch"
            " where kind = $1 and is_active and target in"
            " (select key from meta.view where entity_key = $2 and is_active)"
            " order by created_at, id",
            _VIEW_PATCH_KIND,
            entity_key,
        )
    ]
    view_patch_rows = [row for row in view_patch_rows if str(row.get("module")) in enabled_modules]
    order = resolve_patch_order(
        [str(row.get("module", "?")) for row in patch_rows]
        + [str(row.get("module", "?")) for row in view_patch_rows],
        module_order=module_order,
        entity_key=entity_key,
    )
    rank = {module: index for index, module in enumerate(order)}
    patch_rows.sort(key=lambda row: (rank[str(row.get("module", "?"))], str(row.get("id"))))
    view_patch_rows.sort(key=lambda row: (rank[str(row.get("module", "?"))], str(row.get("id"))))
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
        row_type_rows=row_type_rows,
        enabled_modules=enabled_modules,
        module_order=module_order,
        version=version,
    )
    workflow_row = await connection.fetchrow(
        "select entity_key, module, name, definition, is_active from meta.workflow"
        " where entity_key = $1 and is_active",
        entity_key,
    )
    table_name = str(entity_row["table_name"])
    not_null = await _fetch_not_null_columns(connection, [table_name])
    document = compile_entity_document(
        entity=_row_dict(entity_row),
        fields=field_rows,
        entity_patches=patch_rows,
        view_patches=view_patch_rows,
        customizations=customization_rows,
        views=view_rows,
        version=version,
        child_columns=child_columns,
        module_order=order,
        workflow=_row_dict(workflow_row) if workflow_row is not None else None,
        not_null=not_null.get(table_name, frozenset()),
    )
    return _remember(cache_key, document)


def _remember(cache_key: _CacheKey, document: CompiledEntity) -> tuple[CompiledEntity, str]:
    """Keep a compiled document; returns it with its ETag."""
    _tenant, _entity, version, fingerprint = cache_key
    etag = compute_etag(version=version, fingerprint=fingerprint)
    _cache.put(cache_key, (document, etag), len(document.model_dump_json()))
    return document, etag


def _unknown_entity(entity_key: str) -> errors.NotFound:
    return errors.NotFound(
        f"Unknown entity {entity_key!r}", code="not_found", params={"entity": entity_key}
    )


def _with_stamps(fingerprint: str, entities: Iterable[CustomEntity]) -> str:
    """The fingerprint of customizations and of what the entities made in the app are now."""
    parts = [fingerprint, *(entity.stamp for entity in entities)]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


async def _compiled_custom_entity(
    connection: EngineConnection,
    entity: CustomEntity,
    row_entities: Mapping[str, CustomEntity],
    *,
    customizations: Sequence[Mapping[str, Any]],
    row_type_rows: Sequence[Mapping[str, Any]],
    version: int,
) -> CompiledEntity:
    """Compile an entity made in the app: no module can patch it or ship views for it."""
    entity_row, field_rows = _made_rows(entity)
    return compile_entity_document(
        entity=entity_row,
        fields=field_rows,
        entity_patches=[],
        customizations=customizations,
        views=[],
        version=version,
        child_columns=await _fetch_child_columns(
            connection,
            entity=entity_row,
            entity_patches=[],
            customizations=customizations,
            row_type_rows=row_type_rows,
            made=row_entities,
        ),
        source=record_source(entity),
    )


#: Pending invalidation scopes coalesced from ``meta_changed`` payloads.
_pending_scopes: set[tuple[str | None, str | None]] = set()
_pending_all: bool = False
_pending_scheduled: bool = False

#: Listener (re)connections established in this process (test hook).
_listener_connects: int = 0


def _parse_notification(payload: str) -> tuple[str | None, str | None]:
    """Split a ``meta_changed`` payload into a ``(tenant, entity)`` scope.

    Legacy bare-module payloads (``sync_module_metadata``) and anything
    unparsable evict everything; a JSON object with either field scopes the
    eviction to the matching cached documents (``None`` matches all).
    """
    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None, None
    if not isinstance(data, Mapping):
        return None, None
    tenant = data.get("tenant_id")
    entity = data.get("entity_key")
    if data.get("module") is not None and entity is None:
        return None, None
    return (
        str(tenant) if tenant is not None else None,
        str(entity) if entity is not None else None,
    )


def _evict_scope(tenant_id: str | None, entity_key: str | None) -> int:
    """Evict the cache entries matching one scope; returns evicted count."""
    if tenant_id is None:
        mark_catalog_hooks_stale()  # a catalog change, not a tenant customization
    return _cache.drop_where(
        lambda key: (
            (tenant_id is None or key[0] == tenant_id)
            and (entity_key is None or key[1] == entity_key)
        )
    )


def _drain_pending() -> int:
    """Apply every coalesced scope; returns total evicted (test hook)."""
    global _pending_all
    with _pending_lock:
        scopes = set(_pending_scopes)
        _pending_scopes.clear()
        evict_all = _pending_all
        _pending_all = False
    if evict_all:
        return _evict_scope(None, None)
    return sum(_evict_scope(tenant, entity) for tenant, entity in scopes)


def _drain_soon() -> None:
    global _pending_scheduled
    _pending_scheduled = False
    _drain_pending()


def _enqueue_invalidation(payload: str) -> None:
    """Coalesce one notification; drains inline without a running loop.

    Bursts of writes collapse into one scope set (capped: past
    ``_PENDING_SCOPE_CAP`` distinct scopes the entry degrades to a full
    eviction, so memory stays bounded). With a running event loop the drain
    is deferred to ``loop.call_soon`` so request handling never blocks;
    without one — plain unit tests — it drains inline.
    """
    global _pending_all, _pending_scheduled
    scope = _parse_notification(payload)
    if scope[0] is None:
        # A platform change (module sync or install): reload the catalog
        # hooks at once, not only when the coalesced drain runs.
        mark_catalog_hooks_stale()
    with _pending_lock:
        _pending_scopes.add(scope)
        if len(_pending_scopes) > _PENDING_SCOPE_CAP:
            _pending_scopes.clear()
            _pending_all = True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _drain_pending()
        return
    if not _pending_scheduled:
        _pending_scheduled = True
        loop.call_soon(_drain_soon)


def _handle_notification(connection: object, pid: int, channel: str, payload: str) -> None:
    del connection, pid, channel  # the payload carries the whole scope.
    _enqueue_invalidation(payload)


async def _supervise_meta_listener(url: str, seed: asyncpg.Connection | None = None) -> None:
    """Hold one ``meta_changed`` subscription; reconnect with backoff.

    The cache is cleared after every (re)connect because notifications may
    have been missed during the outage. Cancellation closes the connection
    and returns silently — the lifespan owns the task. The reconnect loop
    itself lives in :mod:`erp_core.realtime` and is shared with the
    realtime-hints listener.
    """

    def _on_connected() -> None:
        global _listener_connects
        _listener_connects += 1
        invalidate_all_cached()
        logger.info(
            "listening for %s to evict compiled metadata (connection #%d)",
            _NOTIFY_CHANNEL,
            _listener_connects,
        )

    await supervise_channel_listener(
        url,
        _NOTIFY_CHANNEL,
        _handle_notification,
        application_name="justerp-meta-listener",
        on_connected=_on_connected,
        seed=seed,
    )


async def start_meta_invalidation_listener(
    *, database_url: str | None = None, wait_for_database: bool = False
) -> asyncio.Task[None] | None:
    """Start the ``meta_changed`` listener that evicts the compiled cache.

    Returns the background supervisor task, or ``None`` when no database is
    reachable (tests, offline work): compilation keeps working, it just
    never gets push eviction. With ``wait_for_database`` the task tries until
    there is one instead. The caller owns the task and must cancel it
    on shutdown.
    """
    url = database_url
    if url is None:
        url = EngineSettings().database_url.get_secret_value()
    if wait_for_database:
        return asyncio.create_task(_supervise_meta_listener(url), name="meta-changed-listener")
    try:
        connection = await asyncpg.connect(
            url,
            timeout=5,
            server_settings={"application_name": "justerp-meta-listener"},
            connection_class=CheckedConnection,
        )
    except Exception:
        logger.warning(
            "compiled metadata cache: no database for %s listener; running without eviction",
            _NOTIFY_CHANNEL,
            exc_info=True,
        )
        return None
    return asyncio.create_task(
        _supervise_meta_listener(url, seed=connection), name="meta-changed-listener"
    )
