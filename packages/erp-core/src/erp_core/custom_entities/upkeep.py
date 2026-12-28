"""Keeping the typed copies right: fill new ones, find and repair differences (ADR 0016).

``custom`` is the truth. Nothing here changes it, and nothing here is needed for a
record to be shown. A copy that is not filled yet is not used, and one that differs,
which only a write past the write layer can cause, is found every night and by
``erp records check``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import asyncpg

from erp_core import queue
from erp_core.custom_entities.applied import CustomEntity, applied_entities, applied_entity_of
from erp_core.custom_entities.copies import Copy, copy_sql, lock_layout
from erp_core.data import update
from erp_core.kernel.meta_changed import publish_meta_changed
from erp_core.kernel.schema.records import COPY_COLUMNS
from erp_core.tables import CUSTOM_ENTITY_COPY

__all__ = [
    "FILL_JOB",
    "PORTION",
    "Difference",
    "Duplicate",
    "Portion",
    "find_differences",
    "finish_fill",
    "queue_fill",
    "refill_portion",
]

#: The worker job that fills copies (``erp_worker.custom_entities``).
FILL_JOB: Final = "core.fill_record_copies"

#: Records one transaction fills: a write to one of them waits that long.
PORTION: Final = 1000

_QUEUE: Final = "default"
_START: Final = UUID(int=0)
_COLUMNS: Final = tuple(column for columns in COPY_COLUMNS.values() for column in columns)


async def queue_fill(
    connection: Any, *, tenant_id: UUID, entity_id: UUID, after: UUID = _START
) -> None:
    """Have the worker fill the copies of an entity, from the record behind ``after`` on."""
    message = {
        "handler": FILL_JOB,
        "tenant_id": str(tenant_id),
        "payload": {"entity_id": str(entity_id), "after": str(after)},
        "attempts": 0,
    }
    await queue.send(connection, _QUEUE, message)


# ---------------------------------------------------------------------------
# Fill
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Duplicate:
    """A record whose value of a unique field another record has as well."""

    entity: str
    field: str
    record: UUID


@dataclass(frozen=True, slots=True)
class Portion:
    """What :func:`refill_portion` went through."""

    #: The last record of it; ``None`` when there were no more.
    last: UUID | None
    duplicates: tuple[Duplicate, ...] = ()


async def refill_portion(
    connection: Any, *, tenant_id: UUID, entity_id: UUID, after: UUID = _START
) -> Portion:
    """Set the copies of the next records from ``custom``, and empty columns no field has.

    Records that are right already are not written. A unique value that another
    record has too stays without its copy and is reported: which of the two is wrong
    only a person can say.
    """
    entity = await applied_entity_of(connection, tenant_id=tenant_id, entity_id=entity_id)
    if entity is None:
        return Portion(None)
    layout = (await lock_layout(connection, tenant_id=tenant_id, entity_id=entity_id)).copies
    ids = [
        row["id"]
        for row in await connection.fetch(
            f"SELECT id FROM {entity.table} WHERE tenant_id = $1 AND entity_id = $2 AND id > $3"  # noqa: S608 one of two table names
            " ORDER BY id LIMIT $4 FOR NO KEY UPDATE",
            tenant_id,
            entity_id,
            after,
            PORTION,
        )
    ]
    if not ids:
        return Portion(None)
    wanted = {copy.column: copy_sql(copy, tenant="$1") for copy in layout}
    unique = {copy.column: copy.field for copy in layout if copy.for_unique}
    others = {column: value for column, value in wanted.items() if column not in unique}
    await _set(connection, entity, ids, {**_unowned(layout), **others})
    for column in unique:  # a wrong unique value would be in the way of the right one
        wrong = _differs({column: wanted[column]})
        await _set(connection, entity, ids, {column: "NULL"}, wrong)
    duplicates: list[Duplicate] = []
    for column, field in unique.items():
        value = {column: wanted[column]}
        try:
            async with connection.transaction():
                await _set(connection, entity, ids, value)
        except asyncpg.UniqueViolationError:
            duplicates += [
                Duplicate(entity.key, field, record)
                for record in ids
                if not await _fits(connection, entity, record, value)
            ]
    return Portion(ids[-1], tuple(duplicates))


async def _fits(
    connection: Any, entity: CustomEntity, record: UUID, value: Mapping[str, str]
) -> bool:
    try:
        async with connection.transaction():
            await _set(connection, entity, [record], value)
    except asyncpg.UniqueViolationError:
        return False
    return True


async def _set(
    connection: Any,
    entity: CustomEntity,
    ids: Sequence[UUID],
    values: Mapping[str, str],
    where: str | None = None,
) -> None:
    """Set the columns of the records ``where`` one of them is not right yet."""
    if not values:
        return
    assignments = ", ".join(f'"{column}" = {value}' for column, value in values.items())
    # No write hook: the record stays what it is, so there is nothing to audit.
    await connection.execute(
        f"UPDATE {entity.table} SET {assignments}"  # noqa: S608 table and columns are the kernel's, fields are checked names
        " WHERE tenant_id = $1 AND entity_id = $2 AND id = ANY($3::uuid[])"
        f" AND ({where or _differs(values)})",
        entity.tenant_id,
        entity.id,
        list(ids),
    )


def _differs(values: Mapping[str, str]) -> str:
    return " OR ".join(f'"{column}" IS DISTINCT FROM {value}' for column, value in values.items())


def _unowned(layout: Sequence[Copy]) -> dict[str, str]:
    """The columns that no field has: they are empty."""
    owned = {copy.column for copy in layout}
    return {column: "NULL" for column in _COLUMNS if column not in owned}


async def finish_fill(connection: Any, *, tenant_id: UUID, entity_id: UUID) -> list[str]:
    """Take the copies into use that have every value; the fields whose copies do not.

    Called after a pass over all records. Those that were written meanwhile have
    their copies from the write itself. A text that is too long for a copy keeps its
    field without one: lists then read it from ``custom``, as before. So do those of
    a unique field while two records have the same value.
    """
    await connection.execute(
        "SELECT 1 FROM meta.custom_entity WHERE tenant_id = $1 AND id = $2 FOR UPDATE",
        tenant_id,
        entity_id,
    )
    entity = await applied_entity_of(connection, tenant_id=tenant_id, entity_id=entity_id)
    if entity is None:
        return []
    without: list[str] = []
    changed = False
    for copy in entity.copies:
        if copy.is_complete and not copy.for_unique:
            continue
        # A copy that a pass has set is only empty beside a value it cannot hold.
        lacking = await connection.fetchval(
            f"SELECT EXISTS (SELECT 1 FROM {entity.table}"  # noqa: S608 one of two table names
            " WHERE tenant_id = $1 AND entity_id = $2 AND custom ->> $3 <> ''"
            f' AND "{copy.column}" IS NULL)',
            tenant_id,
            entity_id,
            copy.field,
        )
        if lacking:
            without.append(copy.field)
        if copy.is_complete is not lacking:
            continue
        changed = True
        await update(
            connection,
            CUSTOM_ENTITY_COPY,
            (entity_id, copy.column),
            {"is_complete": not lacking},
            tenant_id=tenant_id,
        )
    if changed:
        await publish_meta_changed(connection, tenant_id=str(tenant_id), entity_key=entity.key)
    return without


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Difference:
    """Copies of one field that do not say what the records say."""

    entity: str
    #: Empty for a column that no field has; there a value is left over.
    field: str
    column: str
    records: int


async def find_differences(connection: Any, *, tenant_id: UUID) -> list[Difference]:
    """Compare every copy with the values of the company's records.

    Not those that are still being filled. A unique one is compared all the same:
    it is empty where two records have the same value.
    """
    found: list[Difference] = []
    for entity in (await applied_entities(connection, tenant_id=tenant_id)).values():
        found += await _differences(connection, entity)
    return found


async def _differences(connection: Any, entity: CustomEntity) -> list[Difference]:
    right = _unowned(entity.copies) | {
        copy.column: copy_sql(copy, tenant="$1")
        for copy in entity.copies
        if copy.is_complete or copy.for_unique
    }
    fields = {copy.column: copy.field for copy in entity.copies}
    counts = ", ".join(
        f"count(*) FILTER (WHERE {_differs({column: value})}) AS {column}"
        for column, value in right.items()
    )
    row = await connection.fetchrow(
        f"SELECT {counts} FROM {entity.table} WHERE tenant_id = $1 AND entity_id = $2",  # noqa: S608 table and columns are the kernel's, fields are checked names
        entity.tenant_id,
        entity.id,
    )
    return [
        Difference(entity.key, fields.get(column, ""), column, int(row[column]))
        for column in right
        if row[column]
    ]
