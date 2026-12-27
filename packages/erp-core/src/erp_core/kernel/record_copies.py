"""Where copies of records are kept, and how an anonymization empties them (issue #568).

Some tables keep copies of records for a while: events carry the changed values,
webhook deliveries what was sent, notifications the text about a document. A copy
must not outlive the anonymization of its record. So every such table

- has the columns ``records`` (``text[]``, the names of the records in the row,
  :func:`~erp_core.kernel.erasures.record_name`) and ``emptied_at``;
- says here which of its columns hold the copy (:func:`keeps_copies`): the kernel
  its own below, a module those of its tables next to their definition.

:func:`forget_copies` then takes the content out of the rows that name an
anonymized record. The row stays, so that anybody can still see that there was an
event, a delivery or a message, when, and about which record.

A row that names :data:`~erp_core.kernel.erasures.ANY_RECORD` is emptied by every
anonymization. A row that names nothing holds no values of records.

The answers of repeatable requests are such copies too, with rules of their own
(:mod:`erp_core.kernel.stored_answers`).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.data import NOW, In, Increment, Table, update, update_where
from erp_core.kernel import stored_answers
from erp_core.kernel.erasures import ANY_RECORD, record_name
from erp_core.kernel.record_locks import documents_of
from erp_core.kernel.schema.writes import kernel_table
from erp_core.tables import OUTBOX, TENANT

__all__ = [
    "ERROR_REMOVED",
    "RecordCopies",
    "copies",
    "forget_copies",
    "forget_field_copies",
    "keeps_copies",
]

#: Stands where the text of an error was that may have quoted a record.
ERROR_REMOVED: Final = "[removed together with the values of the record]"

_ROWS_PER_UPDATE: Final = 1000


@dataclass(frozen=True, slots=True)
class RecordCopies:
    """One table with copies of records."""

    table: Table
    #: Each column with content, and what stands there once it is gone.
    instead: Mapping[str, Any]


#: In the order in which they are emptied. Events come first: their handlers
#: fill the others.
_copies: Final[dict[str, RecordCopies]] = {}


def keeps_copies(table: Table, *, instead: Mapping[str, Any]) -> None:
    """Say that ``table`` keeps copies of records in the columns of ``instead``.

    ``instead`` gives the value that stands in each of them once the copy is gone.
    The table needs an ``id`` and the columns ``records`` and ``emptied_at``. Call
    it where the table is defined; saying the same again changes nothing.
    """
    missing = {"records", "emptied_at", *instead} - set(table.columns)
    if missing or tuple(table.key) != ("id",):
        raise ValueError(f"{table.name} cannot keep copies: no column {sorted(missing) or ['id']}")
    declared = RecordCopies(table, dict(instead))
    if _copies.setdefault(table.name, declared).instead != declared.instead:
        raise ValueError(f"{table.name} says already what stands in place of its copies")


def copies() -> tuple[RecordCopies, ...]:
    """The tables with copies of records that this process knows of."""
    return tuple(_copies.values())


keeps_copies(OUTBOX, instead={"payload": "{}"})
keeps_copies(kernel_table("events.dead_letters"), instead={"last_error": ERROR_REMOVED})


async def forget_copies(
    connection: Any, *, tenant_id: UUID, records: Mapping[str, Collection[UUID]]
) -> int:
    """Empty every copy of ``records`` (ids by entity), which were anonymized.

    Call it in the transaction of the anonymization, after its last change to a
    record and as late as possible: whoever stores a copy from here to the commit
    stores none, or does its work again. Copies go for everybody, also those that
    hold other records too. Rows are named through their document. Returns the
    number of emptied copies.
    """
    await _count_erasure(connection, tenant_id)
    documents = await documents_of(connection, tenant_id=tenant_id, records=records)
    names = [record_name(entity, item) for entity, ids in documents.items() for item in ids]
    names.append(ANY_RECORD)
    emptied = await stored_answers.empty_answers(connection, tenant_id=tenant_id, names=names)
    for table in await _installed(connection):
        emptied += await _empty(
            connection,
            table,
            tenant_id,
            "EXISTS (SELECT 1 FROM unnest(records) AS held"
            " WHERE held IN (SELECT unnest($2::text[])))",
            names,
        )
    return emptied


async def forget_field_copies(
    connection: Any, *, tenant_id: UUID, entities: Collection[str], field: str
) -> int:
    """Empty every copy of a record of ``entities`` that has a value under ``field``.

    For a custom field whose values are cleared: nobody can tell any more which
    records had one. Returns the number of emptied copies.
    """
    await _count_erasure(connection, tenant_id)
    emptied = await stored_answers.empty_answers_with_field(
        connection, tenant_id=tenant_id, entities=entities, field=field
    )
    for table in await _installed(connection):
        content = " || ' ' || ".join(f"coalesce({name}::text, '')" for name in table.instead)
        emptied += await _empty(
            connection,
            table,
            tenant_id,
            f"{stored_answers.OF_ENTITIES} AND strpos({content}, $3) > 0",
            list(entities),
            stored_answers.as_json_key(field),
        )
    return emptied


async def _count_erasure(connection: Any, tenant_id: UUID) -> None:
    """First of all, so that nobody stores a copy behind the back of what follows."""
    await update(connection, TENANT, tenant_id, {"erasures": Increment(1)})


async def _installed(connection: Any) -> list[RecordCopies]:
    """The tables that exist: a module can be in the build without being installed."""
    rows = await connection.fetch(
        "SELECT name FROM unnest($1::text[]) AS name WHERE to_regclass(name) IS NOT NULL",
        list(_copies),
    )
    there = {str(row["name"]) for row in rows}
    return [table for name, table in _copies.items() if name in there]


async def _empty(
    connection: Any, copies: RecordCopies, tenant_id: UUID, condition: str, *arguments: Any
) -> int:
    # One order for everybody who empties several: two of them could wait for each other.
    rows = await connection.fetch(
        f"SELECT id FROM {copies.table.name}"  # noqa: S608 a declared table and fixed conditions
        f" WHERE tenant_id = $1 AND emptied_at IS NULL AND records <> '{{}}' AND {condition}"
        " ORDER BY id FOR UPDATE",
        tenant_id,
        *arguments,
    )
    ids = [row["id"] for row in rows]
    for start in range(0, len(ids), _ROWS_PER_UPDATE):
        await update_where(
            connection,
            copies.table,
            {**copies.instead, "emptied_at": NOW},
            {"id": In(ids[start : start + _ROWS_PER_UPDATE])},
            tenant_id=tenant_id,
        )
    return len(ids)
