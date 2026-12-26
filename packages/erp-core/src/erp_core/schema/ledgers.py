"""The storage a ``ledger`` block implies (ARCHITECTURE.md §20, ADR 0013).

:mod:`erp_core.ledger` posts to the entry table with four link columns, and
keeps one row per dimension combination in ``<table>_balance``. Both follow
from the ``ledger`` block, so a module declares neither.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from erp_core.kernel.schema.field_types import is_stored
from erp_core.kernel.schema.names import bounded_identifier
from erp_core.schema.errors import SchemaError

__all__ = ["balance_table", "balance_table_name", "posting_link_columns", "posting_link_indexes"]


#: What shapes a table or its columns, and so has no effect on a balance view.
_ENTITY_STORAGE_KEYS: Final = (
    "internal_columns",
    "checks",
    "indexes",
    "singleton",
    "submittable",
    "is_child",
    "ledger",
)
_FIELD_STORAGE_KEYS: Final = ("unique", "unique_field", "default", "on_delete", "column")


def posting_link_columns(entity_key: str) -> list[dict[str, Any]]:
    """What :mod:`erp_core.ledger` writes on every entry besides the fields."""
    return [
        {"name": "source_entity", "type": "data"},
        {"name": "source_id", "type": "uuid"},
        {"name": "reversal_of", "type": "link", "target": entity_key},
        {"name": "is_reversal", "type": "check"},
    ]


def posting_link_indexes(table: str) -> list[dict[str, Any]]:
    """The access path from a source document to its entries."""
    return [
        {
            "name": bounded_identifier(f"ix_{table}_source"),
            "columns": ["source_entity", "source_id"],
        }
    ]


def balance_table_name(definition: Mapping[str, Any]) -> str:
    """``schema.table`` of a ledger entity's balance cache."""
    return f"{definition['table']}_balance"


def balance_table(
    ledger_key: str,
    ledger: Mapping[str, Any],
    view: tuple[str, Mapping[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(columns, indexes)`` of the balance cache of ``ledger``.

    ``view`` is the read-only entity that shows the cache to users, if there is
    one. The ledger decides the columns; the view may only show them.
    """
    block = ledger["ledger"]
    fields = {str(field["name"]): field for field in ledger.get("fields", []) if is_stored(field)}
    dimensions, amounts = list(block["dimensions"]), list(block["amounts"])
    missing = [name for name in (*dimensions, *amounts) if name not in fields]
    if missing:
        raise SchemaError(f"{ledger_key}: ledger field(s) {', '.join(missing)} have no column")
    if view is not None:
        _check_view(ledger_key, fields, {*dimensions, *amounts}, *view)
    columns = [_dimension_column(fields[name]) for name in dimensions]
    columns += [
        {"name": name, "type": fields[name]["type"], "required": True, "default": 0}
        for name in amounts
    ]
    table = str(ledger["table"]).partition(".")[2]
    unique = {
        "name": bounded_identifier(f"uq_{table}_balance_dims"),
        "columns": dimensions,
        "unique": True,
    }
    return columns, [unique]


def _dimension_column(field: Mapping[str, Any]) -> dict[str, Any]:
    column = {key: field[key] for key in ("name", "type", "options", "target") if key in field}
    column["type"] = (field.get("column") or {}).get("type", field["type"])
    return {**column, "required": True}


def _check_view(
    ledger_key: str,
    fields: Mapping[str, Mapping[str, Any]],
    cached: set[str],
    key: str,
    definition: Mapping[str, Any],
) -> None:
    for field in definition.get("fields", []):
        name = str(field["name"])
        source = fields.get(name) if name in cached else None
        if source is None:
            raise SchemaError(
                f"{key}.{name}: this table is the balance cache of {ledger_key}, which holds"
                f" only the ledger's dimensions and amounts ({', '.join(sorted(cached))})"
            )
        ignored = [part for part in _FIELD_STORAGE_KEYS if part in field]
        if ignored:
            raise SchemaError(
                f"{key}.{name}: {', '.join(ignored)} would change nothing here:"
                f" {ledger_key} decides the columns of its balance cache"
            )
        for part in ("type", "target", "options"):
            if field.get(part) != source.get(part):
                raise SchemaError(
                    f"{key}.{name}: {part} {field.get(part)!r} differs from"
                    f" {ledger_key}.{name}, which has {source.get(part)!r}"
                )
    extra = [part for part in _ENTITY_STORAGE_KEYS if definition.get(part)]
    if extra:
        raise SchemaError(
            f"{key}: {', '.join(extra)} have no place on the balance cache of {ledger_key}:"
            " the ledger decides its shape"
        )
