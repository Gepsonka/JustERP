"""What a metadata field says about its column: type, choices, default."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from erp_core.metadata.field_types import COLUMN_SQL_TYPES, NUMERIC_TYPES, UNSTORED_TYPES
from erp_core.schema.errors import SchemaError
from erp_core.schema.sql import quote_literal

__all__ = [
    "column_default",
    "column_type",
    "field_choices",
    "is_stored",
]

#: SQLAlchemy type per Postgres type.
_SQLALCHEMY_TYPES: Final[Mapping[str, Callable[[], sa.types.TypeEngine[Any]]]] = {
    "text": sa.Text,
    "text[]": lambda: postgresql.ARRAY(sa.Text()),
    "bigint": sa.BigInteger,
    "numeric": sa.Numeric,
    "boolean": sa.Boolean,
    "date": sa.Date,
    "timestamptz": lambda: sa.DateTime(timezone=True),
    "time": sa.Time,
    "uuid": sa.Uuid,
    "uuid[]": lambda: postgresql.ARRAY(sa.Uuid()),
    "jsonb": postgresql.JSONB,
    "bytea": postgresql.BYTEA,
}

#: Types only a declared column may have (``internal_columns`` and the tables
#: without an entity): no form or filter knows them.
_DECLARED_ONLY_TYPES: Final[Mapping[str, str]] = {
    "uuid": "uuid",
    "uuid_list": "uuid[]",
    "binary": "bytea",
}

#: Types whose metadata default the engine resolves at write time
#: (``today``), so it never becomes a column default.
_ENGINE_DEFAULT_TYPES: Final = frozenset(
    {"date", "datetime", "time", "link", "dynamic_link", "uuid"}
)

_TEXT_TYPES: Final = frozenset(
    kind for kind, sql_type in COLUMN_SQL_TYPES.items() if sql_type == "text"
)


def is_stored(field: Mapping[str, Any]) -> bool:
    """Whether the field has a column on the entity's own table."""
    return field.get("type") not in UNSTORED_TYPES and field.get("storage", "column") == "column"


def column_type(
    field: Mapping[str, Any], *, where: str, declared: bool = False
) -> sa.types.TypeEngine[Any]:
    """The column type of a field, or of a ``declared`` column that is not a field."""
    kind = str(field["type"])
    override = (field.get("column") or {}).get("type")
    if override is not None:
        if kind != "data" or override != "uuid":
            raise SchemaError(
                f"{where}: 'column.type' is for a 'data' field that holds a uuid, not {kind!r}"
            )
        kind = override
        declared = True
    sql_type = COLUMN_SQL_TYPES.get(kind)
    if sql_type is None and declared:
        sql_type = _DECLARED_ONLY_TYPES.get(kind)
    if sql_type is None:
        raise SchemaError(f"{where}: unknown field type {kind!r}")
    return _SQLALCHEMY_TYPES[sql_type]()


def field_choices(field: Mapping[str, Any], *, where: str) -> list[str]:
    """The closed option list of a select field (``choices``, or legacy ``options``)."""
    if field["type"] not in {"select", "multi_select"}:
        return []
    options = field.get("options") or {}
    choices = options.get("choices", options.get("options")) or []
    if not all(isinstance(choice, str) for choice in choices):
        raise SchemaError(f"{where}: every choice must be a string")
    return list(choices)


def column_default(field: Mapping[str, Any], *, where: str) -> str | None:
    """The column's DEFAULT as SQL: ``column.default``, else the field's own default.

    A ``check`` field is two-valued, so without a default it is false.
    """
    override = field.get("column") or {}
    kind = str(override.get("type", field["type"]))
    if "default" in override:
        value = override["default"]
        if value is not None and kind in _ENGINE_DEFAULT_TYPES:
            raise SchemaError(
                f"{where}: a {kind} column takes no database default; the engine sets it"
            )
    elif kind in _ENGINE_DEFAULT_TYPES:
        return None
    else:
        value = field.get("default", False if kind == "check" else None)
    if value is None:
        return None
    choices = field_choices(field, where=where)
    chosen = value if isinstance(value, list) else [value]
    if choices and not set(map(str, chosen)) <= set(choices):
        raise SchemaError(f"{where}: default {value!r} is not one of its choices {choices}")
    return _default_sql(kind, value, where)


def _default_sql(kind: str, value: object, where: str) -> str:
    """The SQL literal of a default for a column of field type ``kind``."""
    if kind == "check" and isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float) and not isinstance(value, bool):
        number = Decimal(str(value))
        if kind in NUMERIC_TYPES and number.is_finite():
            return format(number, "f")
        # Postgres would round a fraction in a bigint column without a word.
        if kind == "int" and number.is_finite() and number == number.to_integral_value():
            return str(int(number))
    if kind == "json":
        return quote_literal(json.dumps(value, sort_keys=True), where=where)
    if kind == "multi_select" and isinstance(value, list):
        return (
            f"ARRAY[{', '.join(quote_literal(str(item), where=where) for item in value)}]::TEXT[]"
        )
    if isinstance(value, str) and kind in _TEXT_TYPES:
        return quote_literal(value, where=where)
    raise SchemaError(f"{where}: default {value!r} does not fit a {kind} field")
