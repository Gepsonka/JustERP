"""Where the records of an entity made in the app are read from (ADR 0016).

Shipped entities have a table. Here it is a derived table over the shared one,
with the entity's records and the fields that lists filter and sort by as
columns. Postgres plans it like the shared table itself. A field with a complete
copy is that column; one that has none, or whose copy is still being filled, is
read from ``custom``. So no statement has to know which is the case.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from typing import Final
from uuid import UUID

from erp_core.custom_entities.applied import CustomEntity
from erp_core.custom_entities.copies import wanted_copies
from erp_core.custom_values import custom_value_sql
from erp_core.kernel.schema import KERNEL_METADATA
from erp_core.kernel.schema.records import COPY_COLUMNS

__all__ = ["HIDDEN_COLUMNS", "RecordSource", "record_source"]

#: Columns of the shared tables that are no part of a record.
HIDDEN_COLUMNS: Final = frozenset(
    {"entity_id", *(column for columns in COPY_COLUMNS.values() for column in columns)}
)


@dataclass(frozen=True, slots=True)
class RecordSource:
    """The records of one entity as something to read ``FROM``."""

    entity_id: UUID
    table: str
    #: What each field is, in SQL: a copy, or its value in ``custom``.
    fields: tuple[tuple[str, str], ...]
    #: The column with the parent of a tree.
    tree_column: str | None = None

    @property
    def field_names(self) -> frozenset[str]:
        """The fields that are columns of the derived table."""
        return frozenset(name for name, _ in self.fields)

    def sql(self, alias: str | None = None) -> str:
        """The derived table, called ``alias`` or like the shared table."""
        schema, _, table = self.table.partition(".")
        columns = [f'"{column}"' for column in _standard_columns(self.table)]
        columns += [f'{expression} AS "{name}"' for name, expression in self.fields]
        return (
            f'(SELECT {", ".join(columns)} FROM "{schema}"."{table}"'  # noqa: S608 names from the schema and checked fields
            f" WHERE \"entity_id\" = '{self.entity_id}') AS \"{alias or table}\""
        )


@cache
def _standard_columns(table: str) -> tuple[str, ...]:
    names = KERNEL_METADATA.tables[table].c.keys()
    return tuple(name for name in names if name not in HIDDEN_COLUMNS)


def record_source(entity: CustomEntity) -> RecordSource:
    """The source of ``entity``'s records."""
    copies: dict[str, str] = {}
    for copy in entity.copies:
        # The unique column of a text holds the text; other types are texts there.
        if copy.is_complete and (not copy.for_unique or copy.value_type == "text"):
            if copy.field not in copies or not copy.for_unique:
                copies[copy.field] = copy.column
    fields = {
        wish.field: f'"{copies[wish.field]}"'
        if wish.field in copies
        else custom_value_sql(wish.field, wish.value_type, tenant=entity.tenant_id)
        for wish in wanted_copies(entity.definition)
    }
    parent = (entity.definition.get("tree") or {}).get("parent")
    return RecordSource(
        entity_id=entity.id,
        table=entity.table,
        fields=tuple(fields.items()),
        tree_column=copies.get(str(parent)),
    )
