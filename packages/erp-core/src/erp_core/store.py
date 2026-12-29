"""Module-facing data-access layer (issue #303, ``ARCHITECTURE.md`` §6).

``EntityStore`` is the thin typed helper module developers reach for
before hand-writing SQL. It is deliberately **not an ORM**: tables are
generated from YAML metadata, tenancy is enforced by the engine (every
statement names the tenant, issue #343), and the pool runs with prepared statements
disabled for pgbouncer. The store adds one thing on top of the
tenant-scoped connection the caller already holds:

- automatic ``tenant_id`` scoping plus ``deleted_at`` filtering,
- ``WHERE`` through the existing filter compiler (``erp_core.filters``),
  never a second dialect,
- UUID/Decimal/date coercion on reads and writes,
- the ``version`` optimistic-locking column on write.

Its writes go through the single write path (:mod:`erp_core.data.writes`),
so the table's write hooks fire. What the store does **not** do:
permissions, record rules, document lifecycle hooks, validation, naming or
audit. Those stay in the generic API (sections 11-12).
Module service code that already proved access (posting rules, pricing,
jobs) uses the store to stop re-implementing tenant + soft-delete
scoping by hand. Genuinely complex SQL — reporting builders, ledger
aggregations with joins — stays raw.

Typical use (inside a request or job transaction; the connection is the
transaction's tenant-scoped ``TenantConnection``)::

    store = await EntityStore.for_entity(connection, "sales.ItemPrice",
                                          tenant_id=tenant_id)
    row = await store.find_one(
        {"and": [
            {"field": "item", "op": "=", "value": str(item_id)},
            {"field": "currency_code", "op": "=", "value": "USD"},
        ]},
        order_by=["-valid_from", "-id"],
    )

``TableStore`` in this module covers the same tenant-scoping idea for
plain module tables that are **not** metadata entities (no
``meta.entity`` row, no ``deleted_at``/``version``/``custom`` columns,
e.g. ``compliance.export_job``). Entity tables always use
``EntityStore``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Final, Self
from uuid import UUID

import asyncpg

from erp_core import errors
from erp_core.custom_entities.source import RecordSource
from erp_core.custom_values import fitting_values
from erp_core.data.writes import (
    NOW,
    Increment,
    JsonbMerge,
    SharedEntity,
    Table,
    insert,
    update,
)
from erp_core.filters import (
    FieldType,
    FilterField,
    compile_filter,
    compile_to_sql,
)
from erp_core.kernel.document_guards import DocumentTable, register_document_table
from erp_core.kernel.schema.field_types import UNSTORED_TYPES
from erp_core.kernel.schema.records import COPY_COLUMNS

if TYPE_CHECKING:
    from erp_core.metadata.compiler import CompiledEntity

__all__ = ["EntityStore", "TableStore", "entity_write_table"]


_IDENTIFIER: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

#: Metadata field type -> filter value type (mirrors the generic API's
#: ``_FILTERABLE_TYPES`` in ``apps/api`` without importing it: the kernel
#: never imports the API, §9.11). ``table``/``computed``/``json`` and
#: friends have no filter type and stay unfilterable here too.
_FILTERABLE: Final[dict[str, FieldType]] = {
    "data": "text",
    "text": "text",
    "long_text": "text",
    "rich_text": "text",
    "select": "text",
    "attachment": "text",
    "image": "text",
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
}

#: Engine-managed columns a store write never takes from the caller.
_ENGINE_COLUMNS: Final = frozenset(
    {
        "tenant_id",
        "created_at",
        "created_by",
        "modified_at",
        "modified_by",
        "version",
        "custom",
        "deleted_at",
    }
)


#: Standard document columns written besides the entity's own fields
#: (child link columns included for child entities).
_ENTITY_WRITE_COLUMNS: Final = (
    "name",
    "custom",
    "docstatus",
    "workflow_state",
    "owner_id",
    "created_by",
    "modified_by",
    "modified_at",
    "version",
    "deleted_at",
    "parent_id",
    "parent_field",
    "idx",
)


#: The write layer fills these itself and refuses them from anybody else (ADR 0016).
_COPY_COLUMNS: Final = tuple(column for columns in COPY_COLUMNS.values() for column in columns)


def entity_write_table(entity: CompiledEntity) -> Table:
    """The write-layer :class:`Table` of an entity table (§6.2, issue #356).

    The one definition the store and the generic API share: the entity's
    stored columns (``storage: column``, virtual types excluded) plus the
    standard document columns. Built once per table and column set. It
    also registers the entity's document rules (lifecycle, child, ledger,
    tree, version: :mod:`erp_core.kernel.document_guards`) if this process
    has not yet. For an entity made in the app it is the shared table, confined
    to that entity.
    """
    if entity.source is not None:
        return _entity_write_table(
            entity.table,
            _COPY_COLUMNS,
            SharedEntity(entity.source.entity_id, entity.key, entity.source.revision),
        )
    columns = tuple(
        field.name
        for field in entity.fields
        if field.storage != "custom" and field.type not in UNSTORED_TYPES
    )
    register_document_table(DocumentTable.from_compiled(entity))
    return _entity_write_table(entity.table, columns)


@lru_cache(maxsize=1024)
def _entity_write_table(
    name: str, columns: tuple[str, ...], shared: SharedEntity | None = None
) -> Table:
    return Table(
        name,
        columns=(*columns, *_ENTITY_WRITE_COLUMNS),
        tenant_column="tenant_id",
        entity=shared,
        register=False,
    )


def _check_identifier(kind: str, value: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.match(value) is None:
        raise errors.IntegrationError(f"Invalid SQL identifier for {kind}: {value!r}")
    return value


def _split_table(table: str) -> tuple[str, str]:
    schema, dot, name = table.partition(".")
    if not dot or not schema or not name:
        raise errors.IntegrationError(f"Invalid entity table {table!r}: expected 'schema.table'")
    return _check_identifier("schema", schema), _check_identifier("table", name)


def _qualified(schema: str, table: str) -> str:
    return f'"{schema}"."{table}"'


def _offset_placeholders(sql: str, offset: int) -> str:
    return re.sub(r"\$(\d+)", lambda match: f"${int(match.group(1)) + offset}", sql)


def _json_default(value: Any) -> str:
    if isinstance(value, UUID | datetime | date | time | Decimal):
        return str(value) if not isinstance(value, datetime | date | time) else value.isoformat()
    raise TypeError(f"Value of type {type(value).__name__} is not JSON serializable")


def _coerce_uuid(value: Any, *, field_name: str, entity: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except (ValueError, AttributeError, TypeError) as exc:
            raise errors.ValidationError(
                f"Invalid {entity} value for {field_name!r}: not a valid id",
                field_errors=[{"field": field_name, "message": "not a valid id"}],
            ) from exc
    raise errors.ValidationError(
        f"Invalid {entity} value for {field_name!r}: expected a UUID",
        field_errors=[{"field": field_name, "message": "expected a UUID"}],
    )


def _coerce_write_value(field_type: str, value: Any, *, field_name: str, entity: str) -> Any:
    """Coerce one write value to its asyncpg bind type (400 on misuse).

    Mirrors the filter compiler's scalar coercion without importing the
    API's Pydantic models: UUID strings become ``UUID``, numeric strings
    become ``Decimal``/``int``, ISO strings become dates. ``None`` passes
    through (NULL). Mapping/sequence values for ``json`` columns are left
    for :func:`_bind_value` to dump.
    """
    if value is None:
        return None
    if field_type in ("link", "dynamic_link"):
        return _coerce_uuid(value, field_name=field_name, entity=entity)
    if field_type == "int":
        if isinstance(value, bool):
            raise errors.ValidationError(
                f"Invalid {entity} value for {field_name!r}: expected an integer",
                field_errors=[{"field": field_name, "message": "expected an integer"}],
            )
        if isinstance(value, int):
            return value
        if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value.strip()):
            return int(value.strip())
        raise errors.ValidationError(
            f"Invalid {entity} value for {field_name!r}: expected an integer",
            field_errors=[{"field": field_name, "message": "expected an integer"}],
        )
    if field_type in ("decimal", "currency", "percent", "quantity"):
        if isinstance(value, bool):
            raise errors.ValidationError(
                f"Invalid {entity} value for {field_name!r}: expected a number",
                field_errors=[{"field": field_name, "message": "expected a number"}],
            )
        if isinstance(value, Decimal):
            return value
        if isinstance(value, int):
            return Decimal(value)
        if isinstance(value, float):
            if value != value or value in (float("inf"), float("-inf")):  # noqa: PLR0124 NaN check that also works for Decimal
                raise errors.ValidationError(
                    f"Invalid {entity} value for {field_name!r}: non-finite numbers are rejected",
                    field_errors=[{"field": field_name, "message": "must be finite"}],
                )
            return Decimal(str(value))
        if isinstance(value, str):
            try:
                return Decimal(value.strip())
            except InvalidOperation as exc:
                raise errors.ValidationError(
                    f"Invalid {entity} value for {field_name!r}: invalid number",
                    field_errors=[{"field": field_name, "message": "invalid number"}],
                ) from exc
        raise errors.ValidationError(
            f"Invalid {entity} value for {field_name!r}: expected a number",
            field_errors=[{"field": field_name, "message": "expected a number"}],
        )
    if field_type == "check":
        if type(value) is not bool:
            raise errors.ValidationError(
                f"Invalid {entity} value for {field_name!r}: expected true or false",
                field_errors=[{"field": field_name, "message": "expected true or false"}],
            )
        return value
    if field_type == "date":
        if isinstance(value, datetime):
            raise errors.ValidationError(
                f"Invalid {entity} value for {field_name!r}: expected an ISO date",
                field_errors=[{"field": field_name, "message": "expected an ISO date"}],
            )
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value.strip())
            except ValueError as exc:
                raise errors.ValidationError(
                    f"Invalid {entity} value for {field_name!r}: invalid ISO date",
                    field_errors=[{"field": field_name, "message": "invalid ISO date"}],
                ) from exc
        raise errors.ValidationError(
            f"Invalid {entity} value for {field_name!r}: expected an ISO date",
            field_errors=[{"field": field_name, "message": "expected an ISO date"}],
        )
    if field_type == "datetime":
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, date):
            return datetime(value.year, value.month, value.day, tzinfo=UTC)
        elif isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.strip())
            except ValueError as exc:
                raise errors.ValidationError(
                    f"Invalid {entity} value for {field_name!r}: invalid ISO datetime",
                    field_errors=[{"field": field_name, "message": "invalid ISO datetime"}],
                ) from exc
        else:
            raise errors.ValidationError(
                f"Invalid {entity} value for {field_name!r}: expected an ISO datetime",
                field_errors=[{"field": field_name, "message": "expected an ISO datetime"}],
            )
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed
    if field_type == "time":
        if isinstance(value, time):
            return value
        if isinstance(value, str):
            try:
                return time.fromisoformat(value.strip())
            except ValueError as exc:
                raise errors.ValidationError(
                    f"Invalid {entity} value for {field_name!r}: invalid ISO time",
                    field_errors=[{"field": field_name, "message": "invalid ISO time"}],
                ) from exc
        raise errors.ValidationError(
            f"Invalid {entity} value for {field_name!r}: expected an ISO time",
            field_errors=[{"field": field_name, "message": "expected an ISO time"}],
        )
    if isinstance(value, str):
        return value
    raise errors.ValidationError(
        f"Invalid {entity} value for {field_name!r}: expected text",
        field_errors=[{"field": field_name, "message": "expected text"}],
    )


def _bind_value(value: Any) -> Any:
    if isinstance(value, dict | list):
        return json.dumps(value, default=_json_default)
    return value


def _row_to_record(
    row: Mapping[str, Any], fieldtypes: Mapping[str, str], source: RecordSource | None = None
) -> dict[str, Any]:
    """Render one stored row as a flat record (custom merged, types kept).

    Unlike the API's JSON serializer this keeps native ``UUID``/``Decimal``
    /``datetime`` values for Python callers. ``custom`` arrives as ``dict``
    or JSON text over asyncpg; its keys merge to the top level. A value that
    does not fit its field's type (``fieldtypes``) is ``None``. ``source`` is
    where the records of an entity made in the app come from.
    """
    record = dict(row) if source is None else source.own_columns(row)
    raw_custom = record.pop("custom", {})
    custom: dict[str, Any] = {}
    if isinstance(raw_custom, dict):
        custom = raw_custom
    elif isinstance(raw_custom, str) and raw_custom:
        try:
            parsed = json.loads(raw_custom)
        except json.JSONDecodeError as exc:
            raise errors.IntegrationError("Stored custom fields are not valid JSON") from exc
        if isinstance(parsed, dict):
            custom = parsed
    elif raw_custom is None:
        custom = {}
    # A column wins over a custom value from before a module brought it.
    return fitting_values(custom, fieldtypes) | record


_ORDER_PART: Final = re.compile(
    r"^(?P<prefix>-)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:\s+(?P<direction>ASC|DESC))?"
    r"(?:\s+NULLS\s+(?P<nulls>FIRST|LAST))?$",
    re.IGNORECASE,
)


def _parse_order_spec(
    raw: str, *, fields: Mapping[str, FilterField], entity: str
) -> tuple[str, str, str | None]:
    """Parse one ``order_by`` entry to ``(column, direction, nulls)``.

    Accepts ``"field"``, ``"-field"`` and ``"field ASC|DESC [NULLS
    FIRST|LAST]"``. Field names are whitelisted against the compiled
    filter fields (only real columns sort; ``custom.*`` never does, like
    the generic API). The returned column passed identifier validation,
    so rendering it into ``ORDER BY`` is safe.
    """
    text = raw.strip()
    match = _ORDER_PART.match(text)
    if match is None:
        raise errors.ValidationError(
            f"Invalid order_by {raw!r}: expected 'field', '-field' or 'field ASC|DESC'",
            field_errors=[{"field": "order_by", "message": "invalid order_by entry"}],
        )
    name = match.group("name")
    spec = fields.get(name)
    if spec is None or spec.custom_key is not None:
        raise errors.ValidationError(
            f"Invalid order_by {raw!r}: unknown or unsortable field {name!r}",
            field_errors=[{"field": "order_by", "message": f"unknown field {name!r}"}],
        )
    direction = "DESC" if match.group("prefix") else "ASC"
    if match.group("direction"):
        direction = str(match.group("direction")).upper()
    nulls = match.group("nulls")
    column = _check_identifier("column", spec.column)
    return column, direction, str(nulls).upper() if nulls else None


def _normalize_order_by(
    order_by: str | Sequence[str] | None,
) -> list[str]:
    if order_by is None:
        return []
    if isinstance(order_by, str):
        return [part.strip() for part in order_by.split(",") if part.strip()]
    return [str(part).strip() for part in order_by if str(part).strip()]


class EntityStore:
    """Tenant-scoped reads and writes for one compiled entity (issue #303).

    Bound to a :class:`CompiledEntity` so column names, custom storage
    and filter types never come from the caller. Every query adds
    ``tenant_id = $1`` and (unless ``include_deleted``) ``deleted_at IS
    NULL``; values always travel as bound parameters and tree filters
    stay tenant-scoped through the filter compiler.
    """

    def __init__(
        self,
        connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy,
        entity: Any,
        *,
        tenant_id: UUID | str,
    ) -> None:
        from erp_core.metadata.compiler import CompiledEntity

        if not isinstance(entity, CompiledEntity):
            raise errors.IntegrationError(
                "EntityStore needs a CompiledEntity: use "
                "`await EntityStore.for_entity(connection, entity_key, tenant_id=...)` "
                "to load one, or pass the compiled document directly."
            )
        self._connection = connection
        self._entity: CompiledEntity = entity
        self._tenant_id = tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id))
        _split_table(entity.table)  # refuses a name that is none
        self._qualified = entity.from_sql()
        self._fields = _entity_filter_fields(entity)
        columns: list[str] = []
        custom: list[str] = []
        for field in entity.fields:
            if field.type in ("table", "computed"):
                continue
            if field.storage == "custom":
                custom.append(field.name)
            elif field.storage == "column":
                columns.append(field.name)
        self._column_fields = columns
        self._custom_fields = custom
        self._field_types = {field.name: field.type for field in entity.fields}
        self._write_table = entity_write_table(entity)

    @classmethod
    async def for_entity(
        cls,
        connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy,
        entity_key: str,
        *,
        tenant_id: UUID | str,
    ) -> Self:
        """Load the compiled entity and bind a store to it (one metadata read).

        Uses the same cached compile as the generic API, scoped to the
        caller's tenant (customizations are read for ``tenant_id``). Raises
        :class:`NotFound` for unknown entities.
        """
        from erp_core.db import EngineTransaction
        from erp_core.metadata.compiler import get_compiled_entity

        resolved = tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id))
        tx = EngineTransaction(connection, tenant_id=resolved)
        compiled, _ = await get_compiled_entity(tx, tenant_id=resolved, entity_key=entity_key)
        return cls(connection, compiled, tenant_id=resolved)

    @property
    def entity_key(self) -> str:
        """The bound ``Module.Entity`` key."""
        return self._entity.key

    @property
    def tenant_id(self) -> UUID:
        """The tenant every query is scoped to."""
        return self._tenant_id

    async def find_by_id(
        self, document_id: UUID | str, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        """Load one live row by id (``None`` for foreign or soft-deleted ids)."""
        wanted = _coerce_uuid(document_id, field_name="id", entity=self._entity.key)
        clauses = ["tenant_id = $1", "id = $2"]
        params: list[Any] = [self._tenant_id, wanted]
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        row = await self._connection.fetchrow(
            f"SELECT * FROM {self._qualified} WHERE {' AND '.join(clauses)}",
            *params,
        )
        return (
            _row_to_record(row, self._field_types, self._entity.source) if row is not None else None
        )

    async def find_one(
        self,
        where: Mapping[str, Any] | None = None,
        *,
        order_by: str | Sequence[str] | None = None,
        include_deleted: bool = False,
    ) -> dict[str, Any] | None:
        """First row matching the filter DSL (``None`` when nothing matches)."""
        rows = await self.find_many(
            where, order_by=order_by, limit=1, include_deleted=include_deleted
        )
        return rows[0] if rows else None

    async def find_many(
        self,
        where: Mapping[str, Any] | None = None,
        *,
        order_by: str | Sequence[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        """All live rows matching the filter DSL, in ``order_by`` order."""
        if limit is not None and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit < 1
        ):
            raise errors.ValidationError(
                "Invalid limit: expected a positive integer",
                field_errors=[{"field": "limit", "message": "expected a positive integer"}],
            )
        if offset is not None and (
            not isinstance(offset, int) or isinstance(offset, bool) or offset < 0
        ):
            raise errors.ValidationError(
                "Invalid offset: expected a non-negative integer",
                field_errors=[{"field": "offset", "message": "expected a non-negative integer"}],
            )
        clauses = ["tenant_id = $1"]
        params: list[Any] = [self._tenant_id]
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        if where is not None:
            predicate = compile_filter(where, fields=self._fields, tenant_id=self._tenant_id)
            if predicate is not None:
                sql, bound = compile_to_sql(predicate)
                clauses.append(f"({_offset_placeholders(sql, len(params))})")
                params.extend(bound.values())
        query = f"SELECT * FROM {self._qualified} WHERE {' AND '.join(clauses)}"
        order_entries = _normalize_order_by(order_by)
        if order_entries:
            parts: list[str] = []
            for entry in order_entries:
                column, direction, nulls = _parse_order_spec(
                    entry, fields=self._fields, entity=self._entity.key
                )
                fragment = f'"{column}" {direction}'
                if nulls:
                    fragment += f" NULLS {nulls}"
                parts.append(fragment)
            query += " ORDER BY " + ", ".join(parts)
        if limit is not None:
            query += f" LIMIT {int(limit)}"
        if offset is not None:
            query += f" OFFSET {int(offset)}"
        rows = await self._connection.fetch(query, *params)
        return [_row_to_record(row, self._field_types, self._entity.source) for row in rows]

    async def insert(
        self,
        values: Mapping[str, Any],
        *,
        actor_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """Insert one row (tenant-scoped, ``version`` starts at 1).

        ``values`` holds business columns and custom fields only — never
        ``tenant_id``/``version``/``deleted_at``/timestamps. ``name`` is
        required for non-child entities (allocate one with
        ``erp_core.naming.allocate_name`` first); child entities take
        ``parent_id``/``parent_field`` plus ``idx``. Returns the stored
        flat record.
        """
        if not isinstance(values, Mapping):
            raise errors.ValidationError(
                f"Invalid {self._entity.key} values: expected a mapping",
                field_errors=[{"field": "body", "message": "expected a mapping"}],
            )
        entity_key = self._entity.key
        allowed = set(self._column_fields) | set(self._custom_fields)
        if self._entity.is_child:
            allowed |= {"parent_id", "parent_field", "idx", "name", "id"}
        else:
            allowed |= {"name", "id"}
        unknown = sorted(set(values) - allowed)
        if unknown:
            raise errors.ValidationError(
                f"Invalid {entity_key}: unknown field(s) {', '.join(unknown)}",
                field_errors=[
                    {"field": name, "message": f"unknown field {name!r}"} for name in unknown
                ],
            )
        for engine_column in _ENGINE_COLUMNS | {"docstatus", "workflow_state", "owner_id"}:
            if engine_column in values:
                raise errors.ValidationError(
                    f"Invalid {entity_key}: {engine_column!r} is engine-managed",
                    field_errors=[{"field": engine_column, "message": "engine-managed, omit it"}],
                )
        if not self._entity.is_child and "name" not in values:
            raise errors.ValidationError(
                f"Invalid {entity_key}: 'name' is required for insert"
                " (allocate one with erp_core.naming.allocate_name)",
                field_errors=[{"field": "name", "message": "this field is required"}],
            )
        if self._entity.is_child and ("parent_id" not in values or "parent_field" not in values):
            raise errors.ValidationError(
                f"Invalid {entity_key}: child insert needs 'parent_id' and 'parent_field'",
                field_errors=[
                    {"field": "parent_id", "message": "child rows need a parent"},
                    {"field": "parent_field", "message": "child rows need a parent field"},
                ],
            )
        row_values: dict[str, Any] = {}
        if "id" in values:
            row_values["id"] = _coerce_uuid(values["id"], field_name="id", entity=entity_key)
        for name in ("name", *self._column_fields):
            if name in values and name != "id":
                field_type = self._field_types.get(name, "data")
                if name == "name":
                    field_type = "data"
                coerced = _coerce_write_value(
                    field_type, values[name], field_name=name, entity=entity_key
                )
                row_values[name] = _bind_value(coerced)
        if self._entity.is_child:
            for link in ("parent_id", "parent_field", "idx"):
                if link in values:
                    raw = values[link]
                    if link == "parent_id":
                        raw = _coerce_uuid(raw, field_name=link, entity=entity_key)
                    elif link == "idx":
                        raw = _coerce_write_value("int", raw, field_name=link, entity=entity_key)
                    row_values[link] = raw
            row_values.setdefault("idx", 0)
        custom_values: dict[str, Any] = {}
        for name in self._custom_fields:
            if name in values:
                field_type = self._field_types.get(name, "data")
                custom_values[name] = _coerce_write_value(
                    field_type, values[name], field_name=name, entity=entity_key
                )
        row_values["custom"] = json.dumps(custom_values, default=_json_default)
        if actor_id is not None:
            actor = actor_id if isinstance(actor_id, UUID) else UUID(str(actor_id))
            row_values.update(owner_id=actor, created_by=actor, modified_by=actor)
        try:
            row = await insert(
                self._connection, self._write_table, row_values, tenant_id=self._tenant_id
            )
        except asyncpg.UniqueViolationError as exc:
            raise _duplicate_error(entity_key, exc) from exc
        return _row_to_record(row, self._field_types, self._entity.source)

    async def update(
        self,
        document_id: UUID | str,
        values: Mapping[str, Any],
        *,
        expected_version: int | None = None,
        actor_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """Patch one live row, bumping ``version`` (409 on stale version).

        ``values`` holds business columns and custom fields only. Pass
        the ``version`` the caller read as ``expected_version`` for
        optimistic locking; ``None`` skips the check but still bumps the
        version. Raises :class:`NotFound` for foreign or soft-deleted ids.
        """
        if not isinstance(values, Mapping) or not values:
            raise errors.ValidationError(
                f"Invalid {self._entity.key} update: at least one field is required",
                field_errors=[{"field": "body", "message": "at least one field is required"}],
            )
        entity_key = self._entity.key
        allowed = set(self._column_fields) | set(self._custom_fields)
        if self._entity.is_child:
            allowed |= {"idx"}
        unknown = sorted(set(values) - allowed)
        if unknown:
            raise errors.ValidationError(
                f"Invalid {entity_key}: unknown field(s) {', '.join(unknown)}",
                field_errors=[
                    {"field": name, "message": f"unknown field {name!r}"} for name in unknown
                ],
            )
        for engine_column in _ENGINE_COLUMNS | {
            "id",
            "name",
            "docstatus",
            "workflow_state",
            "owner_id",
            "parent_id",
            "parent_field",
        }:
            if engine_column in values:
                raise errors.ValidationError(
                    f"Invalid {entity_key}: {engine_column!r} is engine-managed",
                    field_errors=[{"field": engine_column, "message": "engine-managed, omit it"}],
                )
        if expected_version is not None and (
            isinstance(expected_version, bool) or not isinstance(expected_version, int)
        ):
            raise errors.ValidationError(
                f"Invalid {entity_key} update: 'version' must be an integer",
                field_errors=[{"field": "version", "message": "must be an integer"}],
            )
        wanted = _coerce_uuid(document_id, field_name="id", entity=entity_key)
        custom_patch = {
            name: _coerce_write_value(
                self._field_types.get(name, "data"),
                values[name],
                field_name=name,
                entity=entity_key,
            )
            for name in self._custom_fields
            if name in values
        }
        changes: dict[str, Any] = {}
        for name in self._column_fields:
            if name in values:
                changes[name] = _bind_value(
                    _coerce_write_value(
                        self._field_types.get(name, "data"),
                        values[name],
                        field_name=name,
                        entity=entity_key,
                    )
                )
        if custom_patch:
            changes["custom"] = JsonbMerge(json.dumps(custom_patch, default=_json_default))
        if self._entity.is_child and "idx" in values:
            changes["idx"] = _coerce_write_value(
                "int", values["idx"], field_name="idx", entity=entity_key
            )
        if actor_id is not None:
            changes["modified_by"] = actor_id if isinstance(actor_id, UUID) else UUID(str(actor_id))
        changes["modified_at"] = NOW
        changes["version"] = Increment(1)
        where: dict[str, Any] = {"deleted_at": None}
        if expected_version is not None:
            where["version"] = expected_version
        try:
            row = await update(
                self._connection,
                self._write_table,
                wanted,
                changes,
                where=where,
                tenant_id=self._tenant_id,
            )
        except asyncpg.UniqueViolationError as exc:
            raise _duplicate_error(entity_key, exc) from exc
        if row is not None:
            return _row_to_record(row, self._field_types, self._entity.source)
        reread = await self._connection.fetchrow(
            f"SELECT version FROM {self._qualified}"
            " WHERE tenant_id = $1 AND id = $2 AND deleted_at IS NULL",
            self._tenant_id,
            wanted,
        )
        if reread is None:
            raise errors.NotFound(f"Unknown {entity_key} document {wanted}")
        conflict = errors.ConflictError(
            f"{entity_key} {wanted} was modified concurrently"
            f" (current version: {reread['version']})",
            code="stale_version",
        )
        conflict.details["current_version"] = int(reread["version"])
        raise conflict

    async def soft_delete(
        self,
        document_id: UUID | str,
        *,
        expected_version: int | None = None,
        actor_id: UUID | str | None = None,
    ) -> bool:
        """Soft-delete one live row (``deleted_at = now()``, version bump).

        Returns ``True``; raises :class:`NotFound` for foreign or
        already-deleted ids and :class:`ConflictError` on a stale
        ``expected_version``.
        """
        entity_key = self._entity.key
        wanted = _coerce_uuid(document_id, field_name="id", entity=entity_key)
        if expected_version is not None and (
            isinstance(expected_version, bool) or not isinstance(expected_version, int)
        ):
            raise errors.ValidationError(
                f"Invalid {entity_key} delete: 'version' must be an integer",
                field_errors=[{"field": "version", "message": "must be an integer"}],
            )
        changes: dict[str, Any] = {"deleted_at": NOW, "modified_at": NOW, "version": Increment(1)}
        if actor_id is not None:
            changes["modified_by"] = actor_id if isinstance(actor_id, UUID) else UUID(str(actor_id))
        where: dict[str, Any] = {"deleted_at": None}
        if expected_version is not None:
            where["version"] = expected_version
        row = await update(
            self._connection,
            self._write_table,
            wanted,
            changes,
            where=where,
            tenant_id=self._tenant_id,
        )
        if row is not None:
            return True
        reread = await self._connection.fetchrow(
            f"SELECT version FROM {self._qualified}"
            " WHERE tenant_id = $1 AND id = $2 AND deleted_at IS NULL",
            self._tenant_id,
            wanted,
        )
        if reread is None:
            raise errors.NotFound(f"Unknown {entity_key} document {wanted}")
        conflict = errors.ConflictError(
            f"{entity_key} {wanted} was modified concurrently"
            f" (current version: {reread['version']})",
            code="stale_version",
        )
        conflict.details["current_version"] = int(reread["version"])
        raise conflict


def _entity_filter_fields(entity: Any) -> dict[str, FilterField]:
    """Whitelisted filter fields for one compiled entity (no request input)."""
    from erp_core.metadata.compiler import CompiledEntity

    assert isinstance(entity, CompiledEntity)
    fields: dict[str, FilterField] = {
        "id": FilterField(name="id", column="id", fieldtype="uuid"),
        "name": FilterField(name="name", column="name"),
        "docstatus": FilterField(name="docstatus", column="docstatus", fieldtype="int"),
        "workflow_state": FilterField(name="workflow_state", column="workflow_state"),
        "owner_id": FilterField(name="owner_id", column="owner_id", fieldtype="uuid"),
        "created_at": FilterField(name="created_at", column="created_at", fieldtype="datetime"),
        "created_by": FilterField(name="created_by", column="created_by", fieldtype="uuid"),
        "modified_at": FilterField(name="modified_at", column="modified_at", fieldtype="datetime"),
        "modified_by": FilterField(name="modified_by", column="modified_by", fieldtype="uuid"),
        "version": FilterField(name="version", column="version", fieldtype="int"),
    }
    tree_scope = entity.tree_scope
    for field in entity.fields:
        if field.type in ("table", "computed"):
            continue
        mapped = _FILTERABLE.get(field.type)
        if mapped is None:
            continue
        scope = (
            tree_scope
            if tree_scope is not None and field.name == tree_scope.parent_column
            else None
        )
        if entity.is_selectable(field):
            declared = FilterField(name=field.name, column=field.name, fieldtype=mapped, tree=scope)
            fields[field.name] = declared
            if field.storage == "custom":
                fields[f"custom.{field.name}"] = declared
        elif field.storage == "custom":
            declared = FilterField(
                name=field.name,
                column="custom",
                custom_key=field.name,
                fieldtype=mapped,
                tree=scope,
            )
            fields[field.name] = declared
            fields[f"custom.{field.name}"] = declared
    if entity.is_child:
        fields["parent_id"] = FilterField(name="parent_id", column="parent_id", fieldtype="uuid")
        fields["parent_field"] = FilterField(name="parent_field", column="parent_field")
        fields["idx"] = FilterField(name="idx", column="idx", fieldtype="int")
    return fields


def _duplicate_error(entity_key: str, exc: BaseException) -> errors.ConflictError:
    constraint = getattr(exc, "constraint_name", None) or "unique"
    conflict = errors.ConflictError(
        f"Duplicate {entity_key}: a record with these values already exists",
        field_errors=[{"field": "body", "code": "duplicate", "message": "already exists"}],
        code="duplicate",
    )
    conflict.details["constraint"] = str(constraint)
    return conflict


class TableStore:
    """Tenant-scoped access for plain module tables (no metadata entity).

    Same contract as :class:`EntityStore` minus the entity parts: every
    query adds ``tenant_id = $1`` and, when the table carries it,
    ``deleted_at IS NULL``. Filter fields are caller-provided (built from
    :class:`FilterField`, never from request input), the writable columns
    come from the :class:`~erp_core.data.Table` (writes go through
    :mod:`erp_core.data.writes`), values bind as parameters, and there is
    no ``version`` column handling.
    """

    def __init__(
        self,
        connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy,
        table: Table,
        *,
        tenant_id: UUID | str,
        fields: Mapping[str, FilterField] | None = None,
        has_deleted_at: bool = False,
    ) -> None:
        self._connection = connection
        self._table = table
        self._schema, self._table_name = _split_table(table.name)
        self._qualified = _qualified(self._schema, self._table_name)
        self._tenant_id = tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id))
        self._fields = dict(fields or {})
        self._has_deleted_at = has_deleted_at

    @property
    def tenant_id(self) -> UUID:
        """The tenant every query is scoped to."""
        return self._tenant_id

    def _clauses(self, *, include_deleted: bool = False) -> list[str]:
        clauses = ["tenant_id = $1"]
        if self._has_deleted_at and not include_deleted:
            clauses.append("deleted_at IS NULL")
        return clauses

    async def find_by_id(
        self, row_id: UUID | str, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        """Load one row by id (``None`` for foreign ids)."""
        wanted = _coerce_uuid(row_id, field_name="id", entity=self._table_name)
        clauses = [*self._clauses(include_deleted=include_deleted), "id = $2"]
        row = await self._connection.fetchrow(
            f"SELECT * FROM {self._qualified} WHERE {' AND '.join(clauses)}",
            self._tenant_id,
            wanted,
        )
        return dict(row) if row is not None else None

    async def find_one(
        self,
        where: Mapping[str, Any] | None = None,
        *,
        order_by: str | Sequence[str] | None = None,
        include_deleted: bool = False,
    ) -> dict[str, Any] | None:
        """First row matching the filter DSL (``None`` when nothing matches)."""
        rows = await self.find_many(
            where, order_by=order_by, limit=1, include_deleted=include_deleted
        )
        return rows[0] if rows else None

    async def find_many(
        self,
        where: Mapping[str, Any] | None = None,
        *,
        order_by: str | Sequence[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        """All rows matching the filter DSL, in ``order_by`` order."""
        if limit is not None and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit < 1
        ):
            raise errors.ValidationError(
                "Invalid limit: expected a positive integer",
                field_errors=[{"field": "limit", "message": "expected a positive integer"}],
            )
        if offset is not None and (
            not isinstance(offset, int) or isinstance(offset, bool) or offset < 0
        ):
            raise errors.ValidationError(
                "Invalid offset: expected a non-negative integer",
                field_errors=[{"field": "offset", "message": "expected a non-negative integer"}],
            )
        clauses = self._clauses(include_deleted=include_deleted)
        params: list[Any] = [self._tenant_id]
        if where is not None:
            predicate = compile_filter(where, fields=self._fields, tenant_id=self._tenant_id)
            if predicate is not None:
                sql, bound = compile_to_sql(predicate)
                clauses.append(f"({_offset_placeholders(sql, len(params))})")
                params.extend(bound.values())
        query = f"SELECT * FROM {self._qualified} WHERE {' AND '.join(clauses)}"
        order_entries = _normalize_order_by(order_by)
        if order_entries:
            parts: list[str] = []
            for entry in order_entries:
                column, direction, nulls = _parse_order_spec(
                    entry, fields=self._fields, entity=self._table_name
                )
                fragment = f'"{column}" {direction}'
                if nulls:
                    fragment += f" NULLS {nulls}"
                parts.append(fragment)
            query += " ORDER BY " + ", ".join(parts)
        if limit is not None:
            query += f" LIMIT {int(limit)}"
        if offset is not None:
            query += f" OFFSET {int(offset)}"
        rows = await self._connection.fetch(query, *params)
        return [dict(row) for row in rows]

    async def insert(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one row (tenant-scoped); returns the stored row."""
        if not isinstance(values, Mapping) or not values:
            raise errors.ValidationError(
                "Invalid values: expected a non-empty mapping",
                field_errors=[{"field": "body", "message": "expected a non-empty mapping"}],
            )
        for reserved in ("tenant_id", "deleted_at"):
            if reserved in values:
                raise errors.ValidationError(
                    f"Invalid values: {reserved!r} is engine-managed",
                    field_errors=[{"field": reserved, "message": "engine-managed, omit it"}],
                )
        try:
            return await insert(
                self._connection, self._table, _plain_values(values), tenant_id=self._tenant_id
            )
        except asyncpg.UniqueViolationError as exc:
            raise _duplicate_error(self._table_name, exc) from exc

    async def update(self, row_id: UUID | str, values: Mapping[str, Any]) -> dict[str, Any] | None:
        """Patch one row by id (``None`` for foreign ids); tenant-scoped."""
        if not isinstance(values, Mapping) or not values:
            raise errors.ValidationError(
                "Invalid values: expected a non-empty mapping",
                field_errors=[{"field": "body", "message": "expected a non-empty mapping"}],
            )
        wanted = _coerce_uuid(row_id, field_name="id", entity=self._table_name)
        for reserved in ("id", "tenant_id", "deleted_at", "created_at"):
            if reserved in values:
                raise errors.ValidationError(
                    f"Invalid values: {reserved!r} is engine-managed",
                    field_errors=[{"field": reserved, "message": "engine-managed, omit it"}],
                )
        changes = _plain_values(values)
        # updated_at is conventional; set it when the table declares it.
        if "updated_at" in self._table.columns and "updated_at" not in changes:
            changes["updated_at"] = NOW
        where: dict[str, Any] = {"deleted_at": None} if self._has_deleted_at else {}
        try:
            row = await update(
                self._connection,
                self._table,
                wanted,
                changes,
                where=where,
                tenant_id=self._tenant_id,
            )
        except asyncpg.UniqueViolationError as exc:
            raise _duplicate_error(self._table_name, exc) from exc
        return row


def _plain_values(values: Mapping[str, Any]) -> dict[str, Any]:
    """Bind values for a plain table.

    Plain tables mix jsonb (dict scope) and text[] (list of names): dump
    mappings to JSON, pass sequences through so asyncpg encodes arrays natively.
    """
    return {
        key: json.dumps(value, default=_json_default) if isinstance(value, dict) else value
        for key, value in values.items()
    }
