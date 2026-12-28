"""The rows in the tables of documents, which every run covers with them (issue #599)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any
from uuid import UUID

from erp_compliance import common, limits

__all__ = ["rows_of", "tables_of", "with_rows"]


async def with_rows(
    engine: common.EngineHandle, documents: Mapping[str, Collection[UUID]]
) -> dict[str, list[UUID]]:
    """``documents`` (ids by entity) and their rows."""
    found = {entity: list(ids) for entity, ids in documents.items()}
    for entity, ids in documents.items():
        for child, rows in (await rows_of(engine, entity, ids)).items():
            found[child] = list(dict.fromkeys([*found.get(child, []), *rows]))
    return found


async def rows_of(
    engine: common.EngineHandle, entity_key: str, ids: Collection[UUID]
) -> dict[str, dict[UUID, UUID]]:
    """The rows of the documents ``ids`` by their entity, each with its document."""
    found: dict[str, dict[UUID, UUID]] = {}
    wanted = list(ids)
    for field_name, child_key in await tables_of(engine, entity_key):
        schema, _, table = (await _compiled(engine, child_key)).table.partition(".")
        for start in range(0, len(wanted), limits.SCOPE_PAGE_ROWS):
            rows = await common.child_row_ids(
                engine.tx.connection,
                engine.tenant_id,
                schema=schema,
                table=table,
                parent_ids=wanted[start : start + limits.SCOPE_PAGE_ROWS],
                parent_field=field_name,
            )
            if rows:
                found.setdefault(child_key, {}).update(rows)
    return found


async def tables_of(engine: common.EngineHandle, entity_key: str) -> list[tuple[str, str]]:
    """The table fields of an entity, each with the entity of its rows."""
    from erp_core.metadata.compiler import sql_column_map

    children = sql_column_map(await _compiled(engine, entity_key))["children"]
    return [(str(field), str(child)) for field, child in children.items()]


async def _compiled(engine: common.EngineHandle, entity_key: str) -> Any:
    from erp_core.metadata.compiler import get_compiled_entity

    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    return compiled
