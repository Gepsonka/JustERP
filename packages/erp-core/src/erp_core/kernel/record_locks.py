"""Lock the records a long write goes through, in the order in which people save.

Whoever reads records and later writes them back must hold them in between, or
it puts back what somebody else has changed since. Whoever holds many must take
them in the order everybody else does, or two wait for each other: a save locks
the document first, then its rows.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities.applied import applied_entities, parents_of
from erp_core.custom_entities.names import is_custom
from erp_core.kernel.document_guards import parent_tables

__all__ = ["documents_of", "lock_records"]


@dataclass(frozen=True, slots=True)
class _Place:
    """Where records are: a table, or those of one entity in a shared table (ADR 0016)."""

    table: str
    entity_id: UUID | None = None

    @property
    def order(self) -> tuple[str, str]:
        """The place in the one order in which places are locked."""
        return self.table, str(self.entity_id or "")

    def where(self, tenant_id: UUID, ids: Collection[UUID]) -> tuple[str, list[Any]]:
        """``FROM … WHERE …`` for the records ``ids``, with its values."""
        schema, _, relation = self.table.partition(".")
        records = f'FROM "{schema}"."{relation}" WHERE tenant_id = $1 AND id = ANY($2::uuid[])'
        if self.entity_id is None:
            return records, [tenant_id, list(ids)]
        return f"{records} AND entity_id = $3", [tenant_id, list(ids), self.entity_id]


async def lock_records(
    connection: Any, *, tenant_id: UUID, records: Mapping[str, Collection[UUID]]
) -> None:
    """Lock ``records`` (ids by entity) until the transaction ends.

    Waits for saves under way; read the records after this, not before. All
    documents come first, those of the child rows among ``records`` included,
    then the child rows, each table in the order of the ids. Nobody can save a
    locked document or its rows, but others can still link to it.
    """
    places = await _places(connection, tenant_id, records)
    unknown = sorted(records.keys() - places.keys())
    if unknown:
        raise errors.NotFound(f"Unknown entity {unknown[0]!r}")
    documents: dict[_Place, set[UUID]] = {}
    rows: dict[_Place, set[UUID]] = {}
    for entity_key, ids in records.items():
        place, is_child = places[entity_key]
        kind = rows if is_child else documents
        kind.setdefault(place, set()).update(ids)
        if is_child:
            parents = await _parents(connection, tenant_id, entity_key, place, ids)
            for parent, found in parents.items():
                documents.setdefault(parent, set()).update(found)
    for kind in (documents, rows):
        for place in sorted(kind, key=lambda place: place.order):
            source, values = place.where(tenant_id, kind[place])
            await connection.execute(
                f"SELECT 1 {source} ORDER BY id FOR NO KEY UPDATE",
                *values,
            )


async def documents_of(
    connection: Any, *, tenant_id: UUID, records: Mapping[str, Collection[UUID]]
) -> dict[str, set[UUID]]:
    """The documents among ``records`` and those of the child rows among them, by entity."""
    places = await _places(connection, tenant_id, records)
    documents: dict[str, set[UUID]] = {}
    by_place: dict[_Place, set[UUID]] = {}
    for entity_key, ids in records.items():
        place, is_child = places.get(entity_key, (None, False))
        if place is None or not is_child:
            documents.setdefault(entity_key, set()).update(ids)
            continue
        parents = await _parents(connection, tenant_id, entity_key, place, ids)
        for parent, found in parents.items():
            by_place.setdefault(parent, set()).update(found)
    keys = await _keys_of(connection, tenant_id, by_place)
    for place, found in by_place.items():
        if place in keys:
            documents.setdefault(keys[place], set()).update(found)
    return documents


async def _places(
    connection: Any, tenant_id: UUID, entity_keys: Collection[str]
) -> dict[str, tuple[_Place, bool]]:
    """Where the records of each entity are, and whether they are child rows."""
    places = {
        str(row["key"]): (_Place(str(row["table_name"])), bool(row["is_child"]))
        for row in await connection.fetch(
            "SELECT key, table_name, is_child FROM meta.entity WHERE key = ANY($1::text[])",
            sorted(entity_keys),
        )
    }
    made = await applied_entities(connection, tenant_id=tenant_id, keys=entity_keys)
    return places | {
        key: (_Place(entity.table, entity.id), entity.is_child) for key, entity in made.items()
    }


async def _keys_of(
    connection: Any, tenant_id: UUID, places: Collection[_Place]
) -> dict[_Place, str]:
    """The entity of the documents in each place."""
    keys = {
        _Place(str(row["table_name"])): str(row["key"])
        for row in await connection.fetch(
            "SELECT key, table_name FROM meta.entity"
            " WHERE NOT is_child AND table_name = ANY($1::text[])",
            sorted({place.table for place in places if place.entity_id is None}),
        )
    }
    if any(place.entity_id is not None for place in places):
        made = await applied_entities(connection, tenant_id=tenant_id)
        keys |= {_Place(entity.table, entity.id): key for key, entity in made.items()}
    return keys


async def _parents(
    connection: Any, tenant_id: UUID, child: str, place: _Place, ids: Collection[UUID]
) -> dict[_Place, set[UUID]]:
    """The documents of the child rows ``ids``, by place."""
    source, values = place.where(tenant_id, ids)
    by_field: dict[str, set[UUID]] = {}
    for row in await connection.fetch(
        f"SELECT DISTINCT parent_field, parent_id {source}",
        *values,
    ):
        by_field.setdefault(str(row["parent_field"]), set()).add(row["parent_id"])
    parents: dict[_Place, set[UUID]] = {}
    if not is_custom(child):
        tables = await parent_tables(connection, child, sorted(by_field), tenant_id=tenant_id)
        for field, table in tables.items():
            parents.setdefault(_Place(table), set()).update(by_field[field])
        return parents
    # Several entities can have rows of this one, under fields of the same name.
    made = await parents_of(connection, tenant_id=tenant_id, child=child)
    for (_, field), parent in made.items():
        if field in by_field:
            candidate = _Place(parent.table, parent.id)
            source, values = candidate.where(tenant_id, by_field[field])
            if found := await connection.fetch(f"SELECT id {source}", *values):
                parents.setdefault(candidate, set()).update(row["id"] for row in found)
    return parents
