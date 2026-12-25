"""What a metadata field says about its column: type, choices, default."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from erp_core.schema.errors import SchemaError
from erp_core.schema.sql import quote_literal

__all__ = [
    "COLUMN_TYPES",
    "UNSTORED_TYPES",
    "column_default",
    "field_choices",
    "is_stored",
]

#: Column type per field type (ARCHITECTURE.md §7.2).
COLUMN_TYPES: Final[Mapping[str, Callable[[], sa.types.TypeEngine[Any]]]] = {
    "data": sa.Text,
    "text": sa.Text,
    "long_text": sa.Text,
    "rich_text": sa.Text,
    "select": sa.Text,
    "multi_select": lambda: postgresql.ARRAY(sa.Text()),
    "int": sa.BigInteger,
    "decimal": sa.Numeric,
    "currency": sa.Numeric,
    "percent": sa.Numeric,
    "quantity": sa.Numeric,
    "check": sa.Boolean,
    "date": sa.Date,
    "datetime": lambda: sa.DateTime(timezone=True),
    "time": sa.Time,
    "link": sa.Uuid,
    "dynamic_link": sa.Uuid,
    "json": postgresql.JSONB,
}

#: Field types without a column: child rows live in their own table and files
#: in ``core.attachment``; the rest is computed or layout only.
UNSTORED_TYPES: Final = frozenset(
    {"table", "attachment", "image", "computed", "section", "tab", "column"}
)

#: Types whose metadata default the engine resolves at write time
#: (``today``), so it never becomes a column default.
_ENGINE_DEFAULT_TYPES: Final = frozenset({"date", "datetime", "time", "link", "dynamic_link"})

_NUMERIC_TYPES: Final = frozenset({"int", "decimal", "currency", "percent", "quantity"})


def is_stored(field: Mapping[str, Any]) -> bool:
    """Whether the field has a column on the entity's own table."""
    return field.get("type") not in UNSTORED_TYPES and field.get("storage", "column") == "column"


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
    kind = str(field["type"])
    override = field.get("column") or {}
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
    if kind in _NUMERIC_TYPES and isinstance(value, int | float) and not isinstance(value, bool):
        return format(Decimal(str(value)), "f")
    if kind == "json":
        return quote_literal(json.dumps(value, sort_keys=True), where=where)
    if kind == "multi_select" and isinstance(value, list):
        return (
            f"ARRAY[{', '.join(quote_literal(str(item), where=where) for item in value)}]::text[]"
        )
    if isinstance(value, str) and kind not in {"check", "multi_select", *_NUMERIC_TYPES}:
        return quote_literal(value, where=where)
    raise SchemaError(f"{where}: default {value!r} does not fit a {kind} field")
