"""Records that name a data subject and that no list shows (issue #527).

A cancelled document that somebody deletes keeps its row, and a deleted draft
its history. Both can still hold the person's data. The scheduled part of an
anonymization finds the live records here too, because it has no user to list
them for.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Final
from uuid import UUID

from erp_compliance import common

__all__ = ["deleted_rows", "removed_rows", "rows_of", "same_values", "tells", "with_values"]

#: What people type where they have nothing to say, in small letters and without
#: anything else, and what an anonymization leaves.
_FILLERS: Final = frozenset(
    {
        *("na", "none", "nil", "null", "unknown", "notknown", "notavailable"),
        *("notapplicable", "missing", "empty", "tbd", "tba"),
        *("nincs", "nincsen", "nincsadat", "nincsmegadva", "ismeretlen", "nemismert"),
        *("nemismeretes", "nemelérhető", "nemalkalmazható", "hiányzik", "üres"),
        "".join(filter(str.isalnum, common.REDACTED_TEXT)),
    }
)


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
    """Those of ``ids`` that have a telling value of one of ``others`` in the same column."""
    if not ids or not others:
        return set()
    table = _quoted((await _stored(engine, entity_key)).table)
    same: set[UUID] = set()
    for name in map(common.qi, sorted(columns)):
        rows = await engine.tx.connection.fetch(
            f"SELECT DISTINCT record.id, record.{name} AS value"  # noqa: S608 names from the metadata
            f" FROM {table} AS record JOIN {table} AS other"
            f" ON other.tenant_id = record.tenant_id AND other.{name} = record.{name}"
            " WHERE record.tenant_id = $1 AND record.id = ANY($2::uuid[])"
            " AND other.id = ANY($3::uuid[])",
            engine.tenant_id,
            list(ids),
            list(others),
        )
        same |= {row["id"] for row in rows if tells(row["value"])}
    return same


async def with_values(
    engine: common.EngineHandle, entity_key: str, columns: Collection[str], *, ids: Collection[UUID]
) -> int:
    """How many of ``ids`` still show something in one of the columns."""
    if not columns or not ids:
        return 0
    names = ", ".join(map(common.qi, sorted(columns)))
    rows = await engine.tx.connection.fetch(
        f"SELECT {names} FROM {_quoted((await _stored(engine, entity_key)).table)}"  # noqa: S608
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
        engine.tenant_id,
        list(ids),
    )
    return sum(any(map(_shows, row.values())) for row in rows)


def tells(value: str | None) -> bool:
    """Whether a value says whose it is, and is not only there to fill the field."""
    letters = "".join(filter(str.isalnum, (value or "").casefold()))
    # One character, also repeated, is a filler too: "0000" or "xxx".
    return len(set(letters)) > 1 and letters not in _FILLERS


def _shows(value: str | None) -> bool:
    """Whether a value may be somebody's: a name can be as short as "Ő", or be "Na"."""
    return value != common.REDACTED_TEXT and any(map(str.isalnum, value or ""))


def _quoted(table: str) -> str:
    schema, _, name = table.partition(".")
    return f"{common.qi(schema)}.{common.qi(name)}"


async def _stored(engine: common.EngineHandle, entity_key: str) -> Any:
    from erp_core.metadata.compiler import get_compiled_entity

    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    return compiled
