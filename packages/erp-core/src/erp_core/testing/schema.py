"""Scratch entity tables for integration tests.

A module's tables come from its metadata (ADR 0013). A test that needs a
table of its own, outside any module, gets the same standard columns, keys and
indexes from the same definition here, and adds its fields with ``ALTER
TABLE``.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from erp_core.kernel.schema.standard import add_standard_indexes, standard_columns
from erp_core.schema.fields import column_default, column_type
from erp_core.schema.ledgers import posting_link_columns
from erp_core.schema.sql import raw_sql, schema_ddl

__all__ = ["create_entity_table", "entity_table_ddl"]


def entity_table_ddl(
    schema: str,
    table: str,
    *,
    is_child: bool = False,
    singleton: bool = False,
    ledger: bool = False,
) -> list[str]:
    """The statements that create a standard entity table in an existing schema.

    ``singleton`` allows one row per tenant; ``ledger`` adds the posting links.
    """
    metadata = sa.MetaData(schema=schema)
    built = sa.Table(table, metadata, *standard_columns(table, is_child=is_child))
    add_standard_indexes(built, is_child=is_child, singleton=singleton)
    for column in posting_link_columns(f"{schema}.{table}") if ledger else []:
        where = f"{schema}.{table}.{column['name']}"
        default = column_default(column, where=where)
        built.append_column(
            sa.Column(
                str(column["name"]),
                column_type(column, where=where, declared=True),
                nullable=default is None,
                server_default=None if default is None else raw_sql(default),
            )
        )
    return schema_ddl(metadata)[1:]  # the schema exists


async def create_entity_table(
    connection: Any,
    schema: str,
    table: str,
    *,
    is_child: bool = False,
    singleton: bool = False,
    ledger: bool = False,
) -> None:
    """Create a standard entity table (:func:`entity_table_ddl`) unless it exists."""
    if await connection.fetchval("SELECT to_regclass($1)", f"{schema}.{table}") is not None:
        return
    for statement in entity_table_ddl(
        schema, table, is_child=is_child, singleton=singleton, ledger=ledger
    ):
        await connection.execute(statement)
