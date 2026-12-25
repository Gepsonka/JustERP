"""SQL text for compiled schemas: one dialect, literals, identifiers, whole schemas."""

from __future__ import annotations

import unicodedata
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.elements import ColumnElement

from erp_core.schema.errors import SchemaError

__all__ = [
    "DIALECT",
    "quote_identifier",
    "quote_literal",
    "raw_sql",
    "refuse_control_characters",
    "schema_ddl",
]

#: The dialect every statement is rendered with. The plain Postgres dialect
#: doubles ``%`` for its driver's parameters; asyncpg's leaves SQL alone.
DIALECT: Final[Dialect] = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]


def quote_identifier(name: str) -> str:
    """``name`` for use in SQL text, quoted when it is a reserved word."""
    return DIALECT.identifier_preparer.quote(name)


def quote_literal(value: str, *, where: str) -> str:
    """``value`` as a SQL string literal."""
    refuse_control_characters(value, where=where)
    return "'" + value.replace("'", "''") + "'"


def raw_sql(sql: str) -> ColumnElement[Any]:
    """Finished SQL that SQLAlchemy copies as it is; ``text()`` would look for parameters in it."""
    return sa.literal_column(sql)


def refuse_control_characters(text: str, *, where: str, allow_newline: bool = False) -> None:
    """Refuse characters that a migration file would not carry unchanged.

    Tabs, line breaks and other control characters are invisible in review,
    and Alembic rewrites some of them.
    """
    for character in text:
        if character == "\n" and allow_newline:
            continue
        if unicodedata.category(character) in {"Cc", "Zl", "Zp"}:
            raise SchemaError(
                f"{where}: {text!r} contains the control character {character!r}; remove it"
            )


def schema_ddl(metadata: sa.MetaData) -> list[str]:
    """The statements that create a compiled module schema from nothing, in order.

    What the metadata says, whatever the migrations say: the drift check and
    the tests build the expected schema with it.
    """
    own = [table for table in metadata.sorted_tables if table.schema == metadata.schema]
    indexes = [index for table in own for index in table.indexes]
    foreign_keys = [key for table in own for key in table.foreign_key_constraints]
    elements: list[sa.schema.ExecutableDDLElement] = [
        *(sa.schema.CreateTable(table) for table in own),
        *(sa.schema.CreateIndex(index) for index in sorted(indexes, key=_name)),
        *(sa.schema.AddConstraint(key) for key in sorted(foreign_keys, key=_name)),
    ]
    statements = (str(element.compile(dialect=DIALECT)).strip() for element in elements)
    return [f"CREATE SCHEMA {quote_identifier(str(metadata.schema))}", *statements]


def _name(item: sa.Index | sa.Constraint) -> str:
    return str(item.name)
