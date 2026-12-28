"""The end of an anonymization: records that had to be kept for a time (issue #527).

A run leaves issued records as they are while the law makes the company keep
them. The scheduled job comes back to them with :func:`erase_due`, one portion
after the other: a customer can have more invoices than one night has time for.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from erp_core.sdk import lock_records

from erp_compliance import anonymize, common, copies, linked
from erp_compliance import tables as compliance_tables

__all__ = ["PORTION", "erase_due"]

#: Most kept records that one transaction erases.
PORTION: Final = 500

_Issued = Mapping[str, Mapping[UUID, copies.Kept]]
_Ids = dict[str, set[UUID]]


async def erase_due(
    engine: common.EngineHandle, run: dict[str, Any], *, s3: Any = None, s3_settings: Any = None
) -> tuple[int, bool]:
    """Erase a portion of what a finished run had to keep and whose time is over.

    The person confirmed it with the run. An invoice that was issued since, as an
    amendment of a kept one, is found by the record the run was about. A draft
    goes with the kept record whose values it still shows; other drafts are not
    touched. Returns how many records were erased, and whether more are due.
    """
    scope, result = dict(run["scope"]), dict(run["result"])
    done = {
        entity: {UUID(item) for item in ids}
        for entity, ids in result.get("erased_later", {}).items()
    }
    found = await _found_now(engine, run, scope)
    issued = await copies.issued_records(engine, found)
    now = copies.today()
    due = [
        (entity, item)
        for entity, records in issued.items()
        for item, record in records.items()
        if record.until < now and item not in done.get(entity, set())
    ]
    portion: _Ids = {}
    for entity, item in due[:PORTION]:
        portion.setdefault(entity, set()).add(item)
    erased = 0
    if portion:
        for entity, ids in portion.items():
            done.setdefault(entity, set()).update(ids)
        if len(due) <= PORTION:
            for entity, ids in (await _removed_since(engine, scope, found, done)).items():
                portion.setdefault(entity, set()).update(ids)
                done.setdefault(entity, set()).update(ids)
        for entity, ids in (await _drafts_like(engine, portion, found, issued)).items():
            portion[entity] |= ids
        erased = await _erase(engine, run, scope, portion, result, s3=s3, s3_settings=s3_settings)
    left = {
        entity: {item: kept for item, kept in records.items() if item not in done.get(entity, ())}
        for entity, records in issued.items()
    }
    result["erased_later"] = {
        entity: sorted(str(item) for item in ids) for entity, ids in sorted(done.items())
    }
    waiting = sum(len(records) for records in left.values())
    if waiting or not await copies.modules_off(engine):
        result["kept_rows"] = waiting
    # Otherwise the records of a module that is switched off may still wait.
    for entity, records in left.items():
        counts = result["entities"].setdefault(entity, {"rows": 0})
        counts |= {"kept": copies.named(records), "kept_rows": len(records)}
    if result != run["result"]:
        await compliance_tables.update_result(
            engine.tx.connection, tenant_id=engine.tenant_id, run_id=run["id"], result=result
        )
    return erased, len(due) > PORTION


async def _found_now(
    engine: common.EngineHandle, run: Mapping[str, Any], scope: Mapping[str, Any]
) -> _Ids:
    """The records of the run, and those that name its data subject since."""
    found = {entity: {UUID(item) for item in ids} for entity, ids in run["preview"]["ids"].items()}
    if scope["kind"] == "subject":
        document_id = UUID(scope["document_id"])
        for target in await common.link_targets(engine, str(scope["entity"])):
            for deleted in (False, True):
                rows = await linked.rows_of(engine, target, document_id, deleted=deleted)
                found.setdefault(target.entity, set()).update(rows)
    return found


async def _removed_since(
    engine: common.EngineHandle, scope: Mapping[str, Any], found: _Ids, done: _Ids
) -> _Ids:
    """Drafts that somebody made and deleted after the run: only their history is left."""
    removed: _Ids = {}
    if scope["kind"] == "subject":
        for target in await common.link_targets(engine, str(scope["entity"])):
            known = found.get(target.entity, set()) | done.get(target.entity, set())
            rows = await linked.removed_rows(engine, target, UUID(scope["document_id"]))
            if new := set(rows) - known:
                removed.setdefault(target.entity, set()).update(new)
    return removed


async def _drafts_like(
    engine: common.EngineHandle, portion: _Ids, found: _Ids, issued: _Issued
) -> _Ids:
    """The drafts that still show what the kept records of the portion show.

    Amending a kept record makes one: it has the old name again.
    """
    return {
        entity: set(
            await linked.same_values(
                engine,
                entity,
                await anonymize.personal_columns(engine, entity),
                ids=found.get(entity, set()) - issued.get(entity, {}).keys(),
                others=ids,
            )
        )
        for entity, ids in portion.items()
    }


async def _erase(
    engine: common.EngineHandle,
    run: Mapping[str, Any],
    scope: dict[str, Any],
    portion: _Ids,
    result: dict[str, Any],
    *,
    s3: Any,
    s3_settings: Any,
) -> int:
    """Erase the portion like the run itself did; returns the number of records."""
    connection, tenant_id = engine.tx.connection, engine.tenant_id
    records = {entity: sorted(ids) for entity, ids in portion.items()}
    for feature in anonymize.FORGET_FILES.values():
        await engine.features.call(feature, connection, tenant_id=tenant_id)
    await lock_records(connection, tenant_id=tenant_id, records=records)
    outcome = await anonymize.erase(
        engine, UUID(str(run["id"])), records, scope, s3=s3, s3_settings=s3_settings
    )
    for name in ("attachments_deleted", "attachments_failed"):
        result[name] = [*result.get(name, []), *outcome[name]]
    return sum(len(ids) for ids in records.values())
