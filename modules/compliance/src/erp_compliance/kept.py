"""The end of an anonymization: records that had to be kept for a time (issue #527).

A run leaves issued records as they are while the law makes the company keep
them. The scheduled job comes back to them: :func:`plan` finds what is due,
:func:`erase_part` erases some of it. A customer can have more invoices than one
night has time for, so each part has a transaction of its own. The job also comes
back while a draft still shows the person: issued, it is a record to erase later.

Erasing is final. So a record is only due if the run kept it, or if it names the
person today, and a draft only goes if it clearly shows what a record that goes
shows, and no record that stays.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import Any, Final
from uuid import UUID

from erp_core.sdk import lock_records
from erp_core.time_zones import earliest_today

from erp_compliance import anonymize, common, copies, linked, rows
from erp_compliance import tables as compliance_tables

__all__ = ["PORTION", "Plan", "erase_part", "plan", "settle"]

#: Most kept records that one transaction erases.
PORTION: Final = 500

#: A record: its type and its id.
type Record = tuple[str, UUID]
_Ids = dict[str, set[UUID]]


@dataclass(frozen=True, slots=True)
class Plan:
    """What tonight's job has to do for one finished run."""

    run: Mapping[str, Any]
    #: The issued records of the run by type, also those whose time isn't over.
    issued: Mapping[str, Mapping[UUID, copies.Kept]]
    #: Drafts that name the person, by type.
    drafts: Mapping[str, Collection[UUID]]
    #: Drafts that somebody made and deleted after the run: only their history is left.
    removed: frozenset[Record]
    #: The records to erase, in portions.
    parts: Sequence[Sequence[Record]]


async def plan(engine: common.EngineHandle, run: Mapping[str, Any]) -> Plan:
    """Find what is due of a finished run.

    The person confirmed it with the run. An invoice that was issued since, as an
    amendment of a kept one, is found by the record the run was about.
    """
    done = _erased(run["result"])
    found = await _found_now(engine, run)
    issued = await copies.issued_records(engine, found)
    now = earliest_today()
    due = sorted(
        (entity, item)
        for entity, records in issued.items()
        for item, record in records.items()
        if record.until < now and item not in done.get(entity, ())
    )
    # Every night those of the types that show who they are about, such as invoices. Of all
    # types before the last record is erased, as nobody comes back after that. Without a
    # kept record, the job came for a draft, which may be one of them by now.
    everywhere = bool(due) or not run["result"]["kept_rows"]
    removed = sorted(await _removed_since(engine, run, done, everywhere=everywhere))
    return Plan(
        run=run,
        issued=issued,
        drafts={entity: ids - issued.get(entity, {}).keys() for entity, ids in found.items()},
        removed=frozenset(removed),
        parts=[*batched(removed, PORTION), *batched(due, PORTION)],
    )


async def erase_part(engine: common.EngineHandle, planned: Plan, part: Sequence[Record]) -> int:
    """Erase some records of a plan like the run itself did; returns how many.

    A draft goes with the kept record that it still shows. What another job
    erased meanwhile, or what is to be kept for longer by now, is left out.
    """
    connection, tenant_id = engine.tx.connection, engine.tenant_id
    run_id = UUID(str(planned.run["id"]))
    result = await compliance_tables.lock_result(connection, tenant_id=tenant_id, run_id=run_id)
    done = _erased(result)
    for feature in anonymize.FORGET_FILES.values():
        await engine.features.call(feature, connection, tenant_id=tenant_id)
    # Nobody changes them from here on, so what is compared is what goes.
    candidates = await rows.with_rows(engine, _candidates(planned, part))
    await lock_records(connection, tenant_id=tenant_id, records=candidates)
    records = await _still_due(engine, planned, part, done)
    erased = 0
    if records:
        for entity, ids in records.items():
            done.setdefault(entity, set()).update(ids)
        for entity, ids in (await _drafts_like(engine, planned, records)).items():
            records[entity] |= ids
        outcome = await anonymize.erase(
            engine,
            run_id,
            await rows.with_rows(engine, records),
            dict(planned.run["scope"]),
            s3=None,
            s3_settings=None,
        )
        for name in ("attachments_deleted", "attachments_failed"):
            result[name] = [*result.get(name, []), *outcome[name]]
        for name in ("removed_rows_scrubbed", "saved_filters_deleted"):
            result[name] = result.get(name, 0) + outcome[name]
        # Entities that the company made since the run are left out now, too.
        left_out = {*result.get("entities_left_out", []), *outcome["entities_left_out"]}
        result["entities_left_out"] = sorted(left_out)
        erased = sum(len(ids) for ids in records.values())
    await _store(engine, planned, result, done)
    return erased


async def settle(engine: common.EngineHandle, planned: Plan) -> None:
    """Write down whether the job has to come back for a run with nothing to erase."""
    result = await compliance_tables.lock_result(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        run_id=UUID(str(planned.run["id"])),
    )
    await _store(engine, planned, result, _erased(result))


def _candidates(planned: Plan, part: Sequence[Record]) -> _Ids:
    """The records of ``part``, and the drafts that may go with them."""
    records: _Ids = {}
    for entity, item in part:
        records.setdefault(entity, set(planned.drafts.get(entity, ()))).add(item)
    return records


def _erased(result: Mapping[str, Any]) -> _Ids:
    return {
        entity: {UUID(item) for item in ids}
        for entity, ids in result.get("erased_later", {}).items()
    }


async def _found_now(engine: common.EngineHandle, run: Mapping[str, Any]) -> _Ids:
    """The records that the run kept, and those that name its data subject today.

    Not the others of the run: it emptied them, and whoever has used such a draft
    again has made it about somebody else.
    """
    scope = run["scope"]
    found = {
        entity: {UUID(item) for item in ids} for entity, ids in run["preview"]["kept_ids"].items()
    }
    if scope["kind"] == "subject":
        document_id = UUID(scope["document_id"])
        for target in await common.link_targets(engine, str(scope["entity"])):
            for deleted in (False, True):
                rows = await linked.rows_of(engine, target, document_id, deleted=deleted)
                found.setdefault(target.entity, set()).update(rows)
    return found


async def _removed_since(
    engine: common.EngineHandle, run: Mapping[str, Any], done: _Ids, *, everywhere: bool
) -> set[Record]:
    """Drafts that somebody made and deleted after the run.

    Of the types that keep a copy of the person's data, or ``everywhere`` of all
    that can name the person.
    """
    scope = run["scope"]
    if scope["kind"] != "subject":
        return set()
    subject = str(scope["entity"])
    targets = (
        await common.link_targets(engine, subject)
        if everywhere
        else [common.LinkTarget(*link) for link in await copies.copy_links(engine, subject)]
    )
    removed: set[Record] = set()
    for target in targets:
        known = {UUID(item) for item in run["preview"]["ids"].get(target.entity, ())}
        rows = await linked.removed_rows(engine, target, UUID(scope["document_id"]))
        removed |= {
            (target.entity, row) for row in set(rows) - known - done.get(target.entity, set())
        }
    return removed


async def _still_due(
    engine: common.EngineHandle, planned: Plan, part: Sequence[Record], done: _Ids
) -> _Ids:
    """The records of ``part`` that nobody erased since and whose time is still over."""
    records: _Ids = {}
    asked: _Ids = {}
    for record in part:
        entity, item = record
        if item not in done.get(entity, ()):
            chosen = records if record in planned.removed else asked
            chosen.setdefault(entity, set()).add(item)
    now = earliest_today()
    for entity, issued in (await copies.issued_records(engine, asked)).items():
        if over := {item for item, record in issued.items() if record.until < now}:
            records.setdefault(entity, set()).update(over)
    return records


async def _drafts_like(engine: common.EngineHandle, planned: Plan, records: _Ids) -> _Ids:
    """The drafts that still show who the ``records`` are about.

    Amending a kept record makes one: it has the old name again. One that also
    looks like a record that stays is left for that record: it may correct it.
    """
    now = earliest_today()
    drafts = {entity: set(planned.drafts.get(entity, ())) for entity in records}
    issued_since = await copies.issued_records(engine, drafts)
    alike: _Ids = {}
    for entity, ids in records.items():
        fields = await copies.identifying_fields(engine, entity)
        open_drafts = drafts[entity] - issued_since.get(entity, {}).keys()
        going = await linked.same_values(engine, entity, fields, ids=open_drafts, others=ids)
        issued = {**planned.issued.get(entity, {}), **issued_since.get(entity, {})}
        staying = {item for item, kept in issued.items() if kept.until >= now}
        alike[entity] = going - await linked.same_values(
            engine, entity, fields, ids=going, others=staying
        )
    return alike


async def _store(
    engine: common.EngineHandle, planned: Plan, result: dict[str, Any], done: _Ids
) -> None:
    """Write down what is erased, and what still waits."""
    result["erased_later"] = {
        entity: sorted(str(item) for item in ids) for entity, ids in sorted(done.items())
    }
    waiting = sum(item not in done.get(entity, ()) for entity, item in planned.removed)
    for entity, records in planned.issued.items():
        left = {item: kept for item, kept in records.items() if item not in done.get(entity, ())}
        counts = result["entities"].setdefault(entity, {"rows": 0})
        counts |= {"kept": copies.named(left), "kept_rows": len(left)}
        waiting += len(left)
    result["open_drafts"] = 0
    if not waiting:
        # Nobody comes back after this, so look for what happened meanwhile.
        found = await _found_now(engine, planned.run)
        issued = await copies.issued_records(engine, found)
        waiting = sum(
            item not in done.get(entity, ()) for entity in issued for item in issued[entity]
        )
        for entity, ids in found.items():
            result["open_drafts"] += await linked.with_values(
                engine,
                entity,
                await copies.identifying_fields(engine, entity),
                ids=ids - issued.get(entity, {}).keys(),
            )
    # Otherwise the records of a module that is switched off may still wait.
    if waiting or not await copies.modules_off(engine):
        result["kept_rows"] = waiting
    await compliance_tables.update_result(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        run_id=UUID(str(planned.run["id"])),
        result=result,
    )
