"""What tables a module's metadata asks for, before any SQL (ADR 0013).

Entities, the balance caches of ledger entities and the tables without an
entity (:mod:`erp_core.schema.tables`) all become a :class:`TableSpec`, so the
compiler builds every table in one way.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from erp_core.kernel.schema.field_types import is_stored
from erp_core.schema.errors import SchemaError
from erp_core.schema.ledgers import (
    balance_table,
    balance_table_name,
    posting_link_columns,
    posting_link_indexes,
)
from erp_core.schema.links import check_child_table, child_tables

__all__ = ["ColumnSpec", "TableShape", "TableSpec", "is_entity", "module_table_specs"]


class TableShape(StrEnum):
    """Which standard columns, keys and indexes a table gets."""

    DOCUMENT = "document"
    CHILD = "child"
    #: Only ``id`` (or the declared key) and ``tenant_id``.
    PLAIN = "plain"


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """One column: a field, or a declared column no user sees."""

    definition: Mapping[str, Any]
    is_field: bool

    @property
    def name(self) -> str:
        """The column's name."""
        return str(self.definition["name"])


@dataclass(frozen=True, slots=True)
class TableSpec:
    """One table of a module."""

    #: What errors name: the entity (``crm.Customer``) or the table (``webhooks.delivery_log``).
    key: str
    #: ``schema.table``.
    table: str
    shape: TableShape
    columns: tuple[ColumnSpec, ...]
    checks: tuple[Mapping[str, Any], ...] = ()
    indexes: tuple[Mapping[str, Any], ...] = ()
    singleton: bool = False
    #: Key columns after ``tenant_id``; empty for a generated ``id``.
    primary_key: tuple[str, ...] = ()
    #: The entities whose child rows it holds.
    parents: tuple[str, ...] = ()


def is_entity(definition: Mapping[str, Any]) -> bool:
    """Whether a catalog entry is an entity, not a table without one."""
    return "entity" in definition


def module_table_specs(own: Mapping[str, Mapping[str, Any]]) -> Iterator[TableSpec]:
    """Every table of one module, from its part of the entity catalog."""
    parents = _child_parents(own)
    entities = {key: definition for key, definition in own.items() if is_entity(definition)}
    ledgers = {
        balance_table_name(definition): key
        for key, definition in entities.items()
        if definition.get("ledger") is not None
    }
    views = {
        str(definition["table"]): key
        for key, definition in entities.items()
        if str(definition["table"]) in ledgers
    }
    for key, definition in own.items():
        if not is_entity(definition):
            yield _declared_table(key, definition)
        elif key not in views.values():
            yield _entity_table(key, definition, parents.get(key, ()))
    for table, ledger_key in ledgers.items():
        view = views.get(table)
        columns, indexes = balance_table(
            ledger_key, own[ledger_key], None if view is None else (view, own[view])
        )
        yield TableSpec(
            key=view or f"{ledger_key} balance",
            table=table,
            shape=TableShape.DOCUMENT,
            columns=_declared_columns(view or ledger_key, columns),
            indexes=tuple(indexes),
        )


def _entity_table(key: str, definition: Mapping[str, Any], parents: tuple[str, ...]) -> TableSpec:
    columns = [
        ColumnSpec(field, is_field=True)
        for field in definition.get("fields", [])
        if is_stored(field)
    ]
    declared = list(definition.get("internal_columns", []))
    indexes = list(definition.get("indexes", []))
    if definition.get("ledger") is not None:
        declared += posting_link_columns(key)
        indexes += posting_link_indexes(str(definition["table"]).partition(".")[2])
    return TableSpec(
        key=key,
        table=str(definition["table"]),
        shape=TableShape.CHILD if definition.get("is_child", False) else TableShape.DOCUMENT,
        columns=(*columns, *_declared_columns(key, declared)),
        checks=tuple(definition.get("checks", [])),
        indexes=tuple(indexes),
        singleton=bool(definition.get("singleton", False)),
        parents=parents,
    )


def _declared_table(key: str, definition: Mapping[str, Any]) -> TableSpec:
    document = bool(definition.get("document", False))
    primary_key = tuple(definition.get("primary_key", ()))
    if document and primary_key:
        raise SchemaError(f"{key}: a 'document' table has its own key, leave 'primary_key' out")
    return TableSpec(
        key=key,
        table=str(definition["table"]),
        shape=TableShape.DOCUMENT if document else TableShape.PLAIN,
        columns=_declared_columns(key, definition["columns"]),
        checks=tuple(definition.get("checks", [])),
        indexes=tuple(definition.get("indexes", [])),
        primary_key=primary_key,
    )


def _declared_columns(key: str, columns: list[dict[str, Any]]) -> tuple[ColumnSpec, ...]:
    """Declared columns: their ``default`` is the database's, there is no form."""
    for column in columns:
        _refuse_ignored_keys(f"{key}.{column['name']}", column)
    return tuple(
        ColumnSpec(
            {**column, "column": {"default": column["default"]}} if "default" in column else column,
            is_field=False,
        )
        for column in columns
    )


def _refuse_ignored_keys(where: str, column: Mapping[str, Any]) -> None:
    """A key that does nothing for its type is a mistake about what the column gets."""
    kind = column["type"]
    for part in ("target", "on_delete"):
        if part in column and kind != "link":
            raise SchemaError(f"{where}: {part!r} is only for a 'link', not for {kind!r}")
    if "options" in column and kind not in {"select", "multi_select"}:
        raise SchemaError(f"{where}: 'options' is only for a select, not for {kind!r}")
    if kind == "select" and not (column.get("options") or {}).get("choices"):
        raise SchemaError(f"{where}: a 'select' needs 'options.choices'; free text is 'data'")


def _child_parents(own: Mapping[str, Mapping[str, Any]]) -> dict[str, tuple[str, ...]]:
    """The parent entities of every child entity of the module."""
    parents: dict[str, set[str]] = {}
    for key, definition in own.items():
        for field, target in child_tables(definition):
            check_child_table(key, field, target)
            parents.setdefault(target, set()).add(key)
    return {child: tuple(sorted(keys)) for child, keys in parents.items()}
