"""Scratch entity tables for integration tests.

A module's tables come from its metadata (ADR 0013). A test that needs a
table of its own, outside any module, gets the table that the compiler makes
of an entity without fields, and adds its fields with ``ALTER TABLE``.
"""

from __future__ import annotations

from typing import Any

from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.compiler import compile_table
from erp_core.schema.specs import module_table_specs
from erp_core.schema.sql import tables_ddl

__all__ = ["create_entity_table", "entity_table_ddl"]


def entity_table_ddl(
    schema: str,
    table: str,
    *,
    parent: str | tuple[str, ...] = "",
    singleton: bool = False,
    ledger: bool = False,
) -> list[str]:
    """The statements that create a standard entity table in an existing schema.

    ``parent`` is the table, in the same schema, whose child rows this one
    holds: they go when their parent goes. With several of them the rows have no
    foreign key, as in a module. ``singleton`` allows one row per tenant;
    ``ledger`` adds the posting links, without the balance cache.
    """
    key = f"{schema}.{table}"
    entity: dict[str, Any] = {"entity": table, "table": key, "is_child": bool(parent)}
    entity["singleton"] = singleton
    if ledger:
        entity["ledger"] = {}
    catalog = {key: entity}
    for name in (parent,) if isinstance(parent, str) else parent:
        if not name:
            continue
        holder = catalog.setdefault(
            f"{schema}.{name}", {"entity": name, "table": f"{schema}.{name}"}
        )
        holder["fields"] = [{"name": "rows", "type": "table", "target": key}]
    spec = next(spec for spec in module_table_specs(catalog) if spec.key == key)
    manifest = ModuleManifest(name=schema, title=schema, version="1.0.0")
    return tables_ddl([compile_table(manifest, catalog, spec)])


async def create_entity_table(
    connection: Any,
    schema: str,
    table: str,
    *,
    parent: str | tuple[str, ...] = "",
    singleton: bool = False,
    ledger: bool = False,
) -> None:
    """Create a standard entity table (:func:`entity_table_ddl`) unless it exists."""
    if await connection.fetchval("SELECT to_regclass($1)", f"{schema}.{table}") is not None:
        return
    for statement in entity_table_ddl(
        schema, table, parent=parent, singleton=singleton, ledger=ledger
    ):
        await connection.execute(statement)
