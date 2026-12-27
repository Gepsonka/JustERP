"""Keeping the typed copies right: fill new ones, find and repair differences (ADR 0016).

``custom`` is the truth. Nothing here changes it, and nothing here is needed for a
record to be shown. A copy that is not filled yet is not used, and one that differs,
which only a write past the write layer can cause, is found every night and by
``erp records check``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core import queue
from erp_core.custom_entities.applied import CustomEntity, applied_entities, applied_entity_of
from erp_core.custom_entities.copies import Copy, copy_sql, lock_layout
from erp_core.data import update
from erp_core.kernel.meta_changed import publish_meta_changed
from erp_core.tables import CUSTOM_ENTITY_COPY

__all__ = [
    "FILL_JOB",
    "PORTION",
    "Difference",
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
async def refill_portion(
    connection: Any, *, tenant_id: UUID, entity_id: UUID, after: UUID = _START
) -> UUID | None:
    """Set the copies of the next records from ``custom``; the last of them, if there were any.

    Records that are right already are not written.
    """
    entity = await applied_entity_of(connection, tenant_id=tenant_id, entity_id=entity_id)
    if entity is None:
        return None
    layout = await lock_layout(connection, tenant_id=tenant_id, entity_id=entity_id)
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
    if not ids or not layout:
        return None
    assignments = ", ".join(f'"{copy.column}" = {copy_sql(copy, tenant="$1")}' for copy in layout)
    # No write hook: the record stays what it is, so there is nothing to audit.
    await connection.execute(
        f"UPDATE {entity.table} SET {assignments}"  # noqa: S608 table and columns are the kernel's, fields are checked names
        " WHERE tenant_id = $1 AND entity_id = $2 AND id = ANY($3::uuid[])"
        f" AND ({_differs(layout)})",
        tenant_id,
        entity_id,
        ids,
    )
    last: UUID = ids[-1]
    return last


def _differs(layout: Sequence[Copy]) -> str:
    return " OR ".join(
        f'"{copy.column}" IS DISTINCT FROM {copy_sql(copy, tenant="$1")}' for copy in layout
    )


async def finish_fill(connection: Any, *, tenant_id: UUID, entity_id: UUID) -> list[str]:
    """Take the copies into use that have every value; the fields whose copies do not.

    Called after a pass over all records. Those that were written meanwhile have
    their copies from the write itself. A text that is too long for a copy keeps its
    field without one: lists then read it from ``custom``, as before.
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
        if copy.is_complete:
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
            continue
        changed = True
        await update(
            connection,
            CUSTOM_ENTITY_COPY,
            (entity_id, copy.column),
            {"is_complete": True},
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
    field: str
    column: str
    records: int


async def find_differences(connection: Any, *, tenant_id: UUID) -> list[Difference]:
    """Compare every copy in use with the values of the company's records."""
    found: list[Difference] = []
    for entity in (await applied_entities(connection, tenant_id=tenant_id)).values():
        found += await _differences(connection, entity)
    return found


async def _differences(connection: Any, entity: CustomEntity) -> list[Difference]:
    layout = [copy for copy in entity.copies if copy.is_complete]
    if not layout:
        return []
    counts = ", ".join(
        f"count(*) FILTER (WHERE {_differs([copy])}) AS {copy.column}" for copy in layout
    )
    row = await connection.fetchrow(
        f"SELECT {counts} FROM {entity.table} WHERE tenant_id = $1 AND entity_id = $2",  # noqa: S608 table and columns are the kernel's, fields are checked names
        entity.tenant_id,
        entity.id,
    )
    return [
        Difference(entity.key, copy.field, copy.column, int(row[copy.column]))
        for copy in layout
        if row[copy.column]
    ]
