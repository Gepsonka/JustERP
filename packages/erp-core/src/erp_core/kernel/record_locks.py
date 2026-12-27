"""Lock the records a long write goes through, in the order in which people save.

Whoever reads records and later writes them back must hold them in between, or
it puts back what somebody else has changed since. Whoever holds many must take
them in the order everybody else does, or two wait for each other: a save locks
the document first, then its rows.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities.applied import applied_entities
from erp_core.kernel.document_guards import parent_tables

__all__ = ["lock_records"]


async def lock_records(
    connection: Any, *, tenant_id: UUID, records: Mapping[str, Collection[UUID]]
) -> None:
    """Lock ``records`` (ids by entity) until the transaction ends.

    Waits for saves under way; read the records after this, not before. All
    documents come first, those of the child rows among ``records`` included,
    then the child rows, each table in the order of the ids. Nobody can save a
    locked document or its rows, but others can still link to it.
    """
    tables: dict[str, tuple[str, bool]] = {
        str(row["key"]): (str(row["table_name"]), bool(row["is_child"]))
        for row in await connection.fetch(
            "SELECT key, table_name, is_child FROM meta.entity WHERE key = ANY($1::text[])",
            sorted(records),
        )
    }
    made = await applied_entities(connection, tenant_id=tenant_id, keys=records)
    tables |= {key: (entity.table, entity.is_child) for key, entity in made.items()}
    unknown = sorted(records.keys() - tables.keys())
    if unknown:
        raise errors.NotFound(f"Unknown entity {unknown[0]!r}")
    documents: dict[str, set[UUID]] = {}
    rows: dict[str, set[UUID]] = {}
    for entity_key, ids in records.items():
        table, is_child = tables[entity_key]
        kind = rows if is_child else documents
        kind.setdefault(table, set()).update(ids)
        if kind is rows:
            for parent, found in (
                await _parents(connection, tenant_id, entity_key, table, ids)
            ).items():
                documents.setdefault(parent, set()).update(found)
    for table, wanted in [*sorted(documents.items()), *sorted(rows.items())]:
        await connection.execute(
            f"SELECT 1 FROM {_quoted(table)}"  # noqa: S608 table from the catalog, quoted
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) ORDER BY id FOR NO KEY UPDATE",
            tenant_id,
            list(wanted),
        )


async def _parents(
    connection: Any, tenant_id: UUID, child: str, table: str, ids: Collection[UUID]
) -> dict[str, set[UUID]]:
    """The documents of the child rows ``ids``, by table."""
    found = await connection.fetch(
        f"SELECT DISTINCT parent_field, parent_id FROM {_quoted(table)}"  # noqa: S608 quoted
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
        tenant_id,
        list(ids),
    )
    fields = sorted({str(row["parent_field"]) for row in found})
    tables = await parent_tables(connection, child, fields, tenant_id=tenant_id)
    parents: dict[str, set[UUID]] = {}
    for row in found:
        if str(row["parent_field"]) in tables:
            parents.setdefault(tables[str(row["parent_field"])], set()).add(row["parent_id"])
    return parents


def _quoted(table: str) -> str:
    schema, _, relation = table.partition(".")
    return f'"{schema}"."{relation}"'
