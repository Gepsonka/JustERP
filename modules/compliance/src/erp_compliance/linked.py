"""Records that name a data subject and that no list shows (issue #527).

A cancelled document that somebody deletes keeps its row, and a deleted draft
its history. Both can still hold the person's data. The scheduled part of an
anonymization finds the live records here too, because it has no user to list
them for.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

from erp_compliance import common

__all__ = ["deleted_rows", "removed_rows", "rows_of", "same_values", "with_values"]


async def deleted_rows(
    engine: common.EngineHandle, target: common.LinkTarget, document_id: UUID
) -> list[UUID]:
    """Deleted records of ``target`` that name the document, also those without a row."""
    rows = await rows_of(engine, target, document_id, deleted=True)
    return rows + await removed_rows(engine, target, document_id)


async def rows_of(
    engine: common.EngineHandle, target: common.LinkTarget, document_id: UUID, *, deleted: bool
) -> list[UUID]:
    """The live or the deleted rows of ``target`` that name the document."""
    compiled = await _stored(engine, target.entity)
    field = next(item for item in compiled.fields if item.name == target.field)
    if field.storage != "column":
        return []
    rows = await engine.tx.connection.fetch(
        f"SELECT id FROM {_quoted(compiled.table)}"  # noqa: S608 quoted names from the metadata
        f" WHERE tenant_id = $1 AND {common.qi(target.field)} = $2"
        " AND (deleted_at IS NOT NULL) = $3 ORDER BY id",
        engine.tenant_id,
        # A copy names the record in a text column.
        document_id if field.type == "link" else str(document_id),
        deleted,
    )
    return [row["id"] for row in rows]


async def removed_rows(
    engine: common.EngineHandle, target: common.LinkTarget, document_id: UUID
) -> list[UUID]:
    """Records of ``target`` that named the document and exist no more.

    Deleting a draft removes its row. Its history stays, with the values.
    """
    table = (await _stored(engine, target.entity)).table
    rows = await engine.tx.connection.fetch(
        "SELECT DISTINCT log.document_id AS id FROM audit.change_log AS log"  # noqa: S608 as above
        " WHERE log.tenant_id = $1 AND log.entity = $2 AND log.document_id IS NOT NULL"
        " AND $4 IN (log.diff ->> $3, log.diff -> $3 ->> 'old', log.diff -> $3 ->> 'new')"
        f" AND NOT EXISTS (SELECT 1 FROM {_quoted(table)} AS record"
        " WHERE record.tenant_id = $1 AND record.id = log.document_id) ORDER BY id",
        engine.tenant_id,
        table,
        target.field,
        str(document_id),
    )
    return [row["id"] for row in rows]


async def same_values(
    engine: common.EngineHandle,
    entity_key: str,
    columns: Collection[str],
    *,
    ids: Collection[UUID],
    others: Collection[UUID],
) -> set[UUID]:
    """Those of ``ids`` that have a value of one of ``others`` in the same column.

    Neither an empty value nor what an anonymization leaves is the same.
    """
    if not columns or not ids or not others:
        return set()
    table = _quoted((await _stored(engine, entity_key)).table)
    same = " OR ".join(
        f"(record.{name} = other.{name} AND record.{name} NOT IN ('', $4))"
        for name in map(common.qi, sorted(columns))
    )
    rows = await engine.tx.connection.fetch(
        f"SELECT record.id FROM {table} AS record"  # noqa: S608 quoted names from the metadata
        " WHERE record.tenant_id = $1 AND record.id = ANY($2::uuid[]) AND EXISTS"
        f" (SELECT 1 FROM {table} AS other WHERE other.tenant_id = $1"
        f" AND other.id = ANY($3::uuid[]) AND ({same}))",
        engine.tenant_id,
        list(ids),
        list(others),
        common.REDACTED_TEXT,
    )
    return {row["id"] for row in rows}


async def with_values(
    engine: common.EngineHandle, entity_key: str, columns: Collection[str], *, ids: Collection[UUID]
) -> int:
    """How many of ``ids`` have a value in one of the columns that nobody erased."""
    if not columns or not ids:
        return 0
    some = " OR ".join(f"{common.qi(name)} NOT IN ('', $3)" for name in sorted(columns))
    count = await engine.tx.connection.fetchval(
        f"SELECT count(*) FROM {_quoted((await _stored(engine, entity_key)).table)}"  # noqa: S608
        f" WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND ({some})",
        engine.tenant_id,
        list(ids),
        common.REDACTED_TEXT,
    )
    return int(count)


def _quoted(table: str) -> str:
    schema, _, name = table.partition(".")
    return f"{common.qi(schema)}.{common.qi(name)}"


async def _stored(engine: common.EngineHandle, entity_key: str) -> Any:
    from erp_core.metadata.compiler import get_compiled_entity

    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    return compiled
