"""The end of an anonymization: records that had to be kept for a time (issue #527).

A run leaves issued records as they are while the law makes the company keep
them. The scheduled job comes back to them with :func:`erase_due`.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core.sdk import lock_records

from erp_compliance import anonymize, common, copies, linked
from erp_compliance import tables as compliance_tables

__all__ = ["erase_due"]


async def erase_due(
    engine: common.EngineHandle, run: dict[str, Any], *, s3: Any = None, s3_settings: Any = None
) -> int:
    """Erase what a finished run had to keep and whose time is over; returns the count.

    The person confirmed it with the run. An invoice that was issued since, as an
    amendment of a kept one, is found by the record the run was about. Drafts are
    not touched: somebody is working on them.
    """
    scope, result = dict(run["scope"]), dict(run["result"])
    resolved = {
        entity: {UUID(item) for item in ids} for entity, ids in run["preview"]["ids"].items()
    }
    if scope["kind"] == "subject":
        for target in await common.link_targets(engine, str(scope["entity"])):
            found = await linked.rows_of(engine, target, UUID(scope["document_id"]), deleted=False)
            resolved.setdefault(target.entity, set()).update(found)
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
    if due:
        connection, tenant_id = engine.tx.connection, engine.tenant_id
        for feature in anonymize.FORGET_FILES.values():
            await engine.features.call(feature, connection, tenant_id=tenant_id)
        await lock_records(connection, tenant_id=tenant_id, records=due)
        erased = await anonymize.erase(
            engine, UUID(str(run["id"])), due, scope, s3=s3, s3_settings=s3_settings
        )
        for name in ("attachments_deleted", "attachments_failed"):
            result[name] = [*result.get(name, []), *erased[name]]
        # Entities that the company made since the run are left out now, too.
        left_out = {*result.get("entities_left_out", []), *erased["entities_left_out"]}
        result["entities_left_out"] = sorted(left_out)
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
