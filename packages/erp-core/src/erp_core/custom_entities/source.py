"""Where the records of an entity made in the app are read from (ADR 0016).

Shipped entities have a table. Here it is a derived table over the shared one,
with the entity's records and the fields that lists filter and sort by as
columns. Postgres plans it like the shared table itself. A field with a complete
copy is that column; one that has none, or whose copy is still being filled, is
read from ``custom``. So no statement has to know which is the case.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Final
from uuid import UUID

from erp_core.custom_entities.applied import CustomEntity
from erp_core.custom_entities.copies import wanted_copies
from erp_core.custom_values import custom_value_sql
from erp_core.data.pages import PagePart
from erp_core.kernel.schema import KERNEL_METADATA
from erp_core.kernel.schema.records import COPY_COLUMNS

__all__ = ["HIDDEN_COLUMNS", "RecordSource", "filled_first", "record_source"]

#: Columns of the shared tables that are no part of a record.
HIDDEN_COLUMNS: Final = frozenset(
    {"entity_id", *(column for columns in COPY_COLUMNS.values() for column in columns)}
)


@dataclass(frozen=True, slots=True)
class RecordSource:
    """The records of one entity as something to read ``FROM``."""

    entity_id: UUID
    #: Which definition of it this is.
    revision: UUID
    table: str
    #: What each field is, in SQL: a copy, or its value in ``custom``.
    fields: tuple[tuple[str, str], ...]
    #: The fields that are read from a copy.
    copied: frozenset[str] = frozenset()
    #: The field whose values each unique column keeps apart.
    unique: tuple[tuple[str, str], ...] = ()

    @property
    def field_names(self) -> frozenset[str]:
        """The fields that are columns of the derived table."""
        return frozenset(name for name, _ in self.fields)

    def index_lacks_empty(self, name: str) -> bool:
        """Whether an index has the values of a field in order, but no empty ones.

        Then a list by this field is read in the parts of :func:`filled_first`.
        """
        return name in self.copied

    @property
    def select(self) -> str:
        """The statement behind the derived table."""
        schema, _, table = self.table.partition(".")
        columns = [f'"{column}"' for column in _standard_columns(self.table)]
        columns += [f'{expression} AS "{name}"' for name, expression in self.fields]
        return (
            f'SELECT {", ".join(columns)} FROM "{schema}"."{table}"'  # noqa: S608 names from the schema and checked fields
            f" WHERE \"entity_id\" = '{self.entity_id}'"
        )

    def sql(self, alias: str | None = None) -> str:
        """The derived table, called ``alias`` or like the shared table."""
        return f'({self.select}) AS "{alias or self.table.partition(".")[2]}"'

    def own_columns(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """A row without the copies: a value is shown from ``custom`` and nowhere else."""
        return {
            name: value
            for name, value in row.items()
            if name not in HIDDEN_COLUMNS and name not in self.field_names
        }


def filled_first(
    column: str, direction: str, id_column: str, after: tuple[str | None, str] | None = None
) -> tuple[PagePart, ...]:
    """A list by ``column`` as the records that have a value and, behind them, the others.

    Only the first part is in the order of an index, which has no empty values
    (ADR 0016). In one statement for both, ``NULLS LAST`` and the missing condition
    would each keep Postgres from using it. ``after`` is where the page begins: the
    placeholders of the value, ``None`` for an empty one, and of the id.
    """
    empty = f"{column} IS NULL"
    if after is not None and after[0] is None:
        return (PagePart(f"{empty} AND {id_column} > {after[1]}", f"{id_column} ASC"),)
    filled = f"{column} IS NOT NULL"
    if after is not None:
        beyond = "<" if direction == "desc" else ">"
        # The first condition alone lets the index start at the cursor.
        filled += (
            f" AND {column} {beyond}= {after[0]}"
            f" AND ({column} {beyond} {after[0]} OR {id_column} > {after[1]})"
        )
    order = f"{column} {direction.upper()}, {id_column} ASC"
    return PagePart(filled, order), PagePart(empty, f"{id_column} ASC", only_if_room=True)


@cache
def _standard_columns(table: str) -> tuple[str, ...]:
    names = KERNEL_METADATA.tables[table].c.keys()
    return tuple(name for name in names if name not in HIDDEN_COLUMNS)


def record_source(entity: CustomEntity) -> RecordSource:
    """The source of ``entity``'s records."""
    copies: dict[str, str] = {}
    for copy in entity.copies:
        # The unique column of a text holds the text; other types are texts there.
        holds_value = not copy.for_unique or copy.value_type == "text"
        if copy.is_complete and holds_value and not (copy.for_unique and copy.field in copies):
            copies[copy.field] = copy.column
    fields = {
        wish.field: f'"{copies[wish.field]}"'
        if wish.field in copies
        else custom_value_sql(wish.field, wish.value_type, tenant=entity.tenant_id)
        for wish in wanted_copies(entity.definition)
    }
    return RecordSource(
        entity_id=entity.id,
        revision=entity.revision,
        table=entity.table,
        fields=tuple(fields.items()),
        copied=frozenset(copies.keys() & fields.keys()),
        unique=tuple((copy.column, copy.field) for copy in entity.copies if copy.for_unique),
    )
