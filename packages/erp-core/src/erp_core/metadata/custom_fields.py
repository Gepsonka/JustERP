"""What happens to a custom field's values when the field is deleted (issue #482).

Deleting a field keeps the values in the records. ``meta.deleted_custom_field``
remembers the field's type and whether it held personal data, and the name can
be used again:

- with the same type: the field comes back with its values (an undo), and is
  personal data again unless whoever creates it says otherwise;
- with another type only when no record has a value. Nothing is converted, and
  nothing is thrown away unasked: an administrator clears the values first
  (:func:`start_clearing`), told how many records that changes.

"A record has a value" means any record of the tenant: drafts, submitted and
cancelled documents, those in the trash, child rows. Empty values do not count.

Every path that creates, changes or deletes a field keeps to this: the API and
the configuration apply call :func:`field_deleted` and :func:`check_new_field`,
and store the field in :func:`one_field_per_name`.

Clearing runs in portions of :data:`PORTION` records, each in a transaction of
its own, so nobody waits for the whole table. The last one also empties the copies
that hold a value: stored answers, events and what else is listed in
:mod:`erp_core.kernel.record_copies`. The first one runs in the
administrator's request, the others in the worker job
:data:`CLEAR_VALUES_JOB`. Every record's change is in the audit trail. A field
of that name can be created again when all are done. If the job is lost (it
failed too often), :func:`restart_clearings` sends it again at night, and the
administrator can clear again at any time.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final, NoReturn
from uuid import UUID

import asyncpg

from erp_core import errors, queue
from erp_core.custom_entities.applied import applied_entity
from erp_core.data.writes import (
    NOW,
    In,
    Increment,
    JsonbWithout,
    Table,
    delete,
    update_where,
    upsert,
)
from erp_core.db import EngineConnection
from erp_core.kernel.record_copies import forget_field_copies
from erp_core.store import _qualified, _split_table
from erp_core.tables import DELETED_CUSTOM_FIELD

__all__ = [
    "CLEAR_VALUES_JOB",
    "DROP_INDEX_JOB",
    "PORTION",
    "OldValues",
    "check_new_field",
    "clear_portion",
    "continue_clearing",
    "field_deleted",
    "live_custom_fields",
    "old_values",
    "one_field_per_name",
    "refuse_existing",
    "restart_clearings",
    "start_clearing",
]

#: Worker jobs (``erp_worker.custom_fields``).
CLEAR_VALUES_JOB: Final = "core.clear_custom_field_values"
DROP_INDEX_JOB: Final = "core.drop_custom_field_index"

#: Records one transaction clears.
PORTION: Final = 500

_QUEUE: Final = "default"
#: Allows a tenant one field of a name per entity.
_NAME_INDEX: Final = "uq_customization_custom_field_name"


@dataclass(frozen=True, slots=True)
class OldValues:
    """The values a custom field name has in the tenant's records."""

    records: int
    #: The type of the deleted field they come from, if there is one on record.
    fieldtype: str | None = None
    clearing: bool = False
    #: The deleted field held personal data.
    personal_data: bool = False


@dataclass(frozen=True, slots=True)
class _Name:
    """One custom field name of one tenant's entity."""

    connection: EngineConnection
    tenant_id: UUID
    entity_key: str
    name: str

    async def entity(self) -> Any:
        """The entity's row in the catalog."""
        found = await self.connection.fetchrow(
            "SELECT table_name, is_child, definition ? 'ledger' AS ledger"
            " FROM meta.entity WHERE key = $1",
            self.entity_key,
        )
        if found is None:
            raise errors.NotFound(f"Unknown entity {self.entity_key!r}")
        return found

    async def table(self) -> str:
        """The entity's table, quoted."""
        return _qualified(*_split_table(str((await self.entity())["table_name"])))

    async def records(self) -> int:
        """How many records have a value."""
        return int(
            await self.connection.fetchval(
                f"SELECT count(*) FROM {await self.table()}"  # noqa: S608 quoted table name
                " WHERE custom ->> $2 <> '' AND tenant_id = $1",
                self.tenant_id,
                self.name,
            )
        )

    async def deleted_field(self) -> Any:
        """The deleted field of this name, locked: creating and clearing take turns.

        A clearing that has seen the field deleted must not go on to remove the
        values of one that was created meanwhile.
        """
        return await self.connection.fetchrow(
            "SELECT id, fieldtype, clearing_records, personal_data FROM meta.deleted_custom_field"
            " WHERE tenant_id = $1 AND target = $2 AND name = $3 FOR UPDATE",
            self.tenant_id,
            self.entity_key,
            self.name,
        )

    async def remember(self, definition: Mapping[str, Any], actor: UUID | None) -> None:
        """Keep what the field that was just deleted was."""
        await self._store(
            {
                "fieldtype": str(definition.get("type")),
                "personal_data": definition.get("personal_data") is True,
                "clearing_records": None,
                "deleted_at": NOW,
                "deleted_by": actor,
            }
        )

    async def mark_clearing(self, records: int) -> None:
        """Say that the values of ``records`` records are being cleared."""
        await self._store({"clearing_records": records})

    async def _store(self, values: dict[str, Any]) -> None:
        await upsert(
            self.connection,
            DELETED_CUSTOM_FIELD,
            {"target": self.entity_key, "name": self.name, **values},
            conflict=("target", "name"),
            update=tuple(values),
            tenant_id=self.tenant_id,
        )

    async def exists(self) -> bool:
        """Whether the tenant has a custom field of this name."""
        return bool(
            await self.connection.fetchval(
                "SELECT EXISTS (SELECT 1 FROM meta.customization WHERE tenant_id = $1"
                " AND target = $2 AND kind = 'custom_field' AND payload ->> 'name' = $3)",
                self.tenant_id,
                self.entity_key,
                self.name,
            )
        )

    async def finish_clearing(self, row: Any) -> None:
        """No record has a value any more: empty the copies too, and free the name."""
        documents = await self.connection.fetch(
            "SELECT key FROM meta.entity WHERE NOT is_child AND (key = $1 OR EXISTS ("
            " SELECT 1 FROM jsonb_array_elements(coalesce(definition->'fields', '[]')) AS field"
            " WHERE field->>'type' = 'table' AND field->>'target' = $1))",
            self.entity_key,
        )
        await forget_field_copies(
            self.connection,
            tenant_id=self.tenant_id,
            entities=[str(document["key"]) for document in documents],
            field=self.name,
        )
        await self.forget(row)

    async def forget(self, row: Any) -> None:
        if row is not None:
            await delete(self.connection, DELETED_CUSTOM_FIELD, row["id"], tenant_id=self.tenant_id)

    async def enqueue(self, handler: str, *, delay: int = 0, **arguments: Any) -> None:
        await queue.enqueue_job(
            self.connection,
            queue=_QUEUE,
            handler=handler,
            tenant_id=self.tenant_id,
            kwargs={"entity_key": self.entity_key, "name": self.name, **arguments},
            delay_seconds=delay,
        )


async def live_custom_fields(
    connection: EngineConnection, *, tenant_id: UUID, entity_key: str
) -> dict[str, datetime | None]:
    """The fields the entity keeps in ``custom`` for the tenant, and since when.

    A stored value under any other name belongs to a deleted field, and so does
    one in the history that is older than the field of its name. ``None`` is a
    field of a module, or of the entity a company made, which was there from the
    start.
    """
    rows = await connection.fetch(
        "SELECT fieldname AS name, NULL::timestamptz AS since FROM meta.field"
        " WHERE entity_key = $2 AND storage = 'custom' AND is_active"
        " UNION ALL SELECT payload ->> 'name', created_at FROM meta.customization"
        " WHERE target = $2 AND kind = 'custom_field' AND tenant_id = $1",
        tenant_id,
        entity_key,
    )
    live = {str(row["name"]): row["since"] for row in rows}
    made = await applied_entity(connection, tenant_id=tenant_id, key=entity_key)
    if made is not None:
        live |= {str(field["name"]): None for field in made.fields}
    return live


async def old_values(
    connection: EngineConnection, *, tenant_id: UUID, entity_key: str, name: str
) -> OldValues:
    """The values of ``name`` in the tenant's records, whether the field exists or not."""
    field = _Name(connection, tenant_id, entity_key, name)
    return _old_values(await field.records(), await field.deleted_field())


def _old_values(records: int, row: Any) -> OldValues:
    if row is None:
        return OldValues(records)
    return OldValues(
        records, row["fieldtype"], row["clearing_records"] is not None, row["personal_data"]
    )


async def field_deleted(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str,
    field: Mapping[str, Any],
    actor: UUID | None,
) -> None:
    """Remember a field that was just deleted (its definition), and have its index dropped.

    The index goes in a worker job right after the commit: dropping it needs the
    whole table for a moment, which no request may wait for.
    """
    name = _Name(connection, tenant_id, entity_key, str(field.get("name")))
    await name.remember(field, actor)
    await name.enqueue(DROP_INDEX_JOB)


async def check_new_field(
    connection: EngineConnection, *, tenant_id: UUID, entity_key: str, name: str, fieldtype: str
) -> bool:
    """Refuse a new field that would read old values as another type (400).

    Returns whether it brings back values of a field that held personal data.
    Then it does so too, unless its definition says ``personal_data`` itself.

    A ledger takes no custom field at all: only postings write its entries, they
    know no custom fields, and an entry never changes.
    """
    field = _Name(connection, tenant_id, entity_key, name)
    if (await field.entity())["ledger"]:
        message = f"{entity_key!r} is a ledger: its entries cannot have custom fields"
        raise errors.ValidationError(
            message,
            field_errors=[{"field": "name", "message": message}],
            code="custom_field_ledger",
        )
    row = await field.deleted_field()
    if await field.exists():  # somebody else was faster, while this waited for the row
        raise _name_taken(name)
    old = _old_values(await field.records(), row)
    if old.records and (old.clearing or old.fieldtype != fieldtype):
        _refuse(name, old)
    if old.records and fieldtype == "link":
        # They may point to records of another entity.
        _refuse(name, replace(old, fieldtype=None))
    await field.forget(row)
    return old.records > 0 and old.personal_data


@contextmanager
def one_field_per_name(name: str) -> Iterator[None]:
    """Store a new field here: if somebody else has just added one of the name, refuse (400).

    Nobody sees the other's field before it is committed, so only the index
    knows. Two fields of one name would break every request for the entity.
    """
    try:
        yield
    except asyncpg.UniqueViolationError as exc:
        if exc.constraint_name != _NAME_INDEX:
            raise
        raise _name_taken(name) from exc


def _name_taken(name: str) -> errors.ValidationError:
    message = f"field {name!r} already exists"
    return errors.ValidationError(message, field_errors=[{"field": "name", "message": message}])


def _refuse(name: str, old: OldValues) -> NoReturn:
    params = {"name": name, "records": old.records, "type": old.fieldtype}
    if old.clearing:
        code = "custom_field_clearing"
        message = (
            f"The old values of {name!r} are being cleared, {old.records} record(s) are left."
            " Add the field when that is done."
        )
    elif old.fieldtype is None:
        code = "custom_field_unknown_values"
        message = (
            f"{old.records} record(s) still have a value under the name {name!r}, left from an"
            " earlier field. Clear the old values, or choose another name."
        )
    else:
        code = "custom_field_old_values"
        message = (
            f"{old.records} record(s) still have a value of the deleted field {name!r}, which"
            f" had the type {old.fieldtype!r}. Choose that type to get the values back, clear"
            " the old values, or choose another name."
        )
    refusal = errors.ValidationError(
        message,
        field_errors=[{"field": "type", "code": code, "message": message}],
        code=code,
        params=params,
    )
    refusal.details = {
        "old_values": {
            "records": old.records,
            "type": old.fieldtype,
            "clearing": old.clearing,
        }
    }
    raise refusal


def refuse_existing(entity_key: str, name: str) -> NoReturn:
    """The values of a field that is there are not cleared (400)."""
    message = f"{name!r} is a field of {entity_key!r}: delete it first"
    raise errors.ValidationError(
        message,
        field_errors=[{"field": "name", "message": message}],
        code="custom_field_exists",
        params={"name": name},
    )


async def start_clearing(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str,
    name: str,
    records: int,
    actor: UUID | None,
) -> OldValues:
    """Remove the values of the deleted field ``name``; what is left after the first portion.

    ``records`` is the number the administrator confirmed. If it is not the
    number any more, nothing is removed, and neither if the field exists (again).
    """
    field = _Name(connection, tenant_id, entity_key, name)
    row = await field.deleted_field()
    if await field.exists():
        refuse_existing(entity_key, name)
    old = _old_values(await field.records(), row)
    if old.records != records:
        message = f"The number of records with a value for {name!r} is {old.records} now."
        raise errors.ConflictError(
            message,
            code="custom_field_records_changed",
            params={"name": name, "records": old.records},
        )
    if not records:
        # A field that somebody creates now may get values.
        await field.finish_clearing(row)
        return OldValues(0)
    if not old.clearing:
        await field.mark_clearing(records)
    after = await clear_portion(connection, tenant_id=tenant_id, entity_key=entity_key, name=name)
    if after is None:
        return OldValues(0)
    await continue_clearing(
        connection,
        tenant_id=tenant_id,
        entity_key=entity_key,
        name=name,
        actor=actor,
        after=after,
    )
    return OldValues(await field.records(), old.fieldtype, clearing=True)


async def continue_clearing(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str,
    name: str,
    actor: UUID | None,
    after: UUID,
    delay: int = 0,
) -> None:
    """Have the worker go on with the records after ``after``."""
    await _Name(connection, tenant_id, entity_key, name).enqueue(
        CLEAR_VALUES_JOB,
        delay=delay,
        after=str(after),
        actor=None if actor is None else str(actor),
    )


async def restart_clearings(connection: EngineConnection, *, tenant_id: UUID) -> list[str]:
    """Send the job again for every clearing of the tenant that has none; the names.

    A job that failed too often is gone from the queue, and its clearing would
    never end. The caller acts as the worker, which alone may read the queue.
    """
    rows = await connection.fetch(
        "SELECT target, name FROM meta.deleted_custom_field"
        " WHERE clearing_records IS NOT NULL AND tenant_id = $1 ORDER BY target, name",
        tenant_id,
    )
    restarted: list[str] = []
    for row in rows:
        message = queue.job_message(
            CLEAR_VALUES_JOB,
            tenant_id,
            kwargs={"entity_key": row["target"], "name": row["name"]},
        )
        del message["attempts"]  # one that is being tried again is there too
        if not await queue.holds(connection, _QUEUE, message):
            await continue_clearing(
                connection,
                tenant_id=tenant_id,
                entity_key=row["target"],
                name=row["name"],
                actor=None,
                after=_START,
            )
            restarted.append(f"{row['target']}.{row['name']}")
    return restarted


#: Where a pass through the records starts.
_START: Final = UUID(int=0)


async def clear_portion(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str,
    name: str,
    after: UUID = _START,
) -> UUID | None:
    """Clear the next :data:`PORTION` records; where to go on, or ``None`` when all are done.

    A record somebody is just saving is left out and comes with another pass, and
    so are the child rows of such a document: writing them needs a lock on the
    document, and whoever has it may be about to write the same rows. So a
    portion waits for no record. The record keeps its "modified" stamp: nothing
    that it shows has changed, and the lists sort by it.
    """
    field = _Name(connection, tenant_id, entity_key, name)
    row = await field.deleted_field()
    if row is None or row["clearing_records"] is None:
        return None  # done by another run
    table = await field.table()
    child = bool((await field.entity())["is_child"])
    found = await connection.fetch(
        f"SELECT id{', parent_id, parent_field' if child else ''} FROM {table}"  # noqa: S608 quoted
        f" WHERE tenant_id = $1 AND custom ? $2 AND id > $3 ORDER BY id LIMIT {PORTION}",
        tenant_id,
        name,
        after,
    )
    ids = [item["id"] for item in found]
    if child:
        ids = await _with_free_parents(field, found)
    free = await connection.fetch(
        f"SELECT id FROM {table}"  # noqa: S608 quoted table name
        " WHERE tenant_id = $1 AND custom ? $2 AND id = ANY($3::uuid[])"
        " ORDER BY id FOR NO KEY UPDATE SKIP LOCKED",
        tenant_id,
        name,
        ids,
    )
    if free:
        await update_where(
            connection,
            Table(table.replace('"', ""), columns=("custom", "version"), register=False),
            {"custom": JsonbWithout(name), "version": Increment(1)},
            {"id": In([item["id"] for item in free])},
            tenant_id=tenant_id,
        )
    if len(found) == PORTION:
        return UUID(str(found[-1]["id"]))
    if await field.records():
        return _START
    await field.finish_clearing(row)
    return None


async def _with_free_parents(field: _Name, rows: Sequence[Any]) -> list[UUID]:
    """The child rows whose document nobody is writing; the documents are locked now.

    With the lock the child rule takes (:mod:`erp_core.kernel.document_guards`),
    but before the rows, as everybody who saves a document does.
    """
    from erp_core.kernel.document_guards import parent_tables

    connection = field.connection
    wanted: dict[str, list[Any]] = {}
    for row in rows:
        wanted.setdefault(str(row["parent_field"]), []).append(row)
    tables = await parent_tables(
        connection, field.entity_key, sorted(wanted), tenant_id=field.tenant_id
    )
    ids: list[UUID] = []
    for parent_field, items in sorted(wanted.items()):
        parents = {item["parent_id"] for item in items}
        if parent_field in tables:
            table = _qualified(*_split_table(tables[parent_field]))
            locked = await connection.fetch(
                f"SELECT id FROM {table}"  # noqa: S608 quoted table name
                " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) ORDER BY id FOR SHARE SKIP LOCKED",
                field.tenant_id,
                list(parents),
            )
            parents = {row["id"] for row in locked}
        ids += [item["id"] for item in items if item["parent_id"] in parents]
    return ids
