"""Metadata field types and their columns: the one map (ARCHITECTURE.md §7.2).

The schema compiler (:mod:`erp_core.schema.fields`), the ledger's casts
(:mod:`erp_core.ledger`) and the store all read it, so a new field type is
added here once.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

__all__ = ["COLUMN_SQL_TYPES", "NUMERIC_TYPES", "UNSTORED_TYPES", "holds_record_id", "is_stored"]

#: Postgres type of every field type that has a column.
COLUMN_SQL_TYPES: Final[Mapping[str, str]] = {
    "data": "text",
    "text": "text",
    "long_text": "text",
    "rich_text": "text",
    "select": "text",
    "multi_select": "text[]",
    "int": "bigint",
    "decimal": "numeric",
    "currency": "numeric",
    "percent": "numeric",
    "quantity": "numeric",
    "check": "boolean",
    "date": "date",
    "datetime": "timestamptz",
    "time": "time",
    "link": "uuid",
    "dynamic_link": "uuid",
    "json": "jsonb",
}

#: Field types without a column: child rows live in their own table and files
#: in ``core.attachment``; the rest is computed or layout only.
UNSTORED_TYPES: Final = frozenset(
    {"table", "attachment", "image", "computed", "section", "tab", "column"}
)

#: Field types stored as ``numeric``, which would otherwise hold NaN and Infinity.
NUMERIC_TYPES: Final = frozenset(
    kind for kind, sql_type in COLUMN_SQL_TYPES.items() if sql_type == "numeric"
)


def is_stored(field: Mapping[str, Any]) -> bool:
    """Whether the field has a column on the entity's own table."""
    return field.get("type") not in UNSTORED_TYPES and field.get("storage", "column") == "column"


def holds_record_id(field: Mapping[str, Any]) -> bool:
    """Whether a field as written in the entity YAML is a ``data`` field with a uuid column."""
    return field.get("type") == "data" and (field.get("column") or {}).get("type") == "uuid"
