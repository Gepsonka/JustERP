"""The end of an anonymization: records that had to be kept for a time (issue #527).

A run leaves issued records as they are while the law makes the company keep
them. The scheduled job comes back to them with :func:`erase_due`.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core.sdk import lock_records

from erp_compliance import anonymize, common, copies, linked, rows
from erp_compliance import tables as compliance_tables

__all__ = ["erase_due"]


async def erase_due(
    engine: common.EngineHandle, run: dict[str, Any], *, s3: Any = None, s3_settings: Any = None
) -> int:
    """Erase what a finished run had to keep and whose time is over; returns the count.

    The person confirmed it with the run. An invoice that was issued since, as an
    amendment of a kept one, is found by the record the run was about. Drafts are
    not touched: somebody is working on them. What is left of a deleted one goes at once.
    """
    scope, result = dict(run["scope"]), dict(run["result"])
    resolved = {
        entity: {UUID(item) for item in ids} for entity, ids in run["preview"]["ids"].items()
    }
    deleted = await _find_since(engine, scope, resolved)
    issued = await copies.issued_records(engine, resolved)
    done = {entity: set(ids) for entity, ids in result.get("erased_later", {}).items()}
    now = copies.today()
    due = {
        entity: ids
        for entity, records in issued.items()
        if (
            ids := [
                item
                for item, record in records.items()
                if record.until < now and str(item) not in done.get(entity, set())
            ]
        )
    }
    for entity, since in deleted.items():
        if (
            gone := since
            - set(issued.get(entity, ()))
            - {UUID(one) for one in done.get(entity, ())}
        ):
            due[entity] = [*due.get(entity, []), *sorted(gone)]
    if due:
        erased = await _erase(engine, run, due, s3=s3, s3_settings=s3_settings)
        for name in ("attachments_deleted", "attachments_failed"):
            result[name] = [*result.get(name, []), *erased[name]]
        for name in ("removed_rows_scrubbed", "saved_filters_deleted"):
            result[name] = result.get(name, 0) + erased[name]
        for entity, ids in due.items():
            done.setdefault(entity, set()).update(str(item) for item in ids)
    waiting = {
        entity: {item: record for item, record in records.items() if record.until >= now}
        for entity, records in issued.items()
    }
    result["erased_later"] = {entity: sorted(ids) for entity, ids in sorted(done.items())}
    left = sum(len(records) for records in waiting.values())
    if left or not await copies.modules_off(engine):
        result["kept_rows"] = left
    # Otherwise the records of a module that is switched off may still wait.
    for entity, records in waiting.items():
        counts = result["entities"].setdefault(entity, {"rows": 0})
        counts |= {"kept": copies.named(records), "kept_rows": len(records)}
    if result != run["result"]:
        await compliance_tables.update_result(
            engine.tx.connection, tenant_id=engine.tenant_id, run_id=run["id"], result=result
        )
    return sum(len(ids) for ids in due.values())


async def _find_since(
    engine: common.EngineHandle, scope: dict[str, Any], resolved: dict[str, set[UUID]]
) -> dict[str, set[UUID]]:
    """Add the records that name the person since the run to ``resolved``; the deleted ones."""
    deleted: dict[str, set[UUID]] = {}
    if scope["kind"] != "subject":
        return deleted
    person = UUID(scope["document_id"])
    for target in await common.link_targets(engine, str(scope["entity"])):
        found = await linked.rows_of(engine, target, person, deleted=False)
        resolved.setdefault(target.entity, set()).update(found)
    # Only of the record types with copies, such as invoices: the run left nothing else.
    for entity, field in await copies.copy_links(engine, str(scope["entity"])):
        ids = await linked.deleted_rows(engine, common.LinkTarget(entity, field), person)
        known = resolved.setdefault(entity, set())
        deleted.setdefault(entity, set()).update(set(ids) - known)
        known.update(ids)
    return deleted


async def _erase(
    engine: common.EngineHandle,
    run: dict[str, Any],
    due: dict[str, list[UUID]],
    *,
    s3: Any,
    s3_settings: Any,
) -> dict[str, Any]:
    """Erase ``due`` with the rows of the documents, and every copy, as a run does."""
    connection, tenant_id = engine.tx.connection, engine.tenant_id
    for feature in anonymize.FORGET_FILES.values():
        await engine.features.call(feature, connection, tenant_id=tenant_id)
    covered = await rows.with_rows(engine, due)
    await lock_records(connection, tenant_id=tenant_id, records=covered)
    return await anonymize.erase(
        engine, UUID(str(run["id"])), covered, dict(run["scope"]), s3=s3, s3_settings=s3_settings
    )
