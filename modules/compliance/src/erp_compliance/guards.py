"""The anonymization log is append-only: compliance write hooks (issue #357).

``compliance.anonymization_log`` audits every anonymization run (who,
when, scope, entity, counts, field names). It used to be guarded by the
``compliance.reject_log_write`` trigger; these compliance-owned
before-write hooks hold the same rule on every write through the engine's
write layer (:mod:`erp_core.data.writes`), with the trigger's message:

- a log row is never updated or deleted;
- a run that has log rows is never deleted, because its foreign key would
  cascade the delete into the log, where no hook sees it (the trigger, a
  row trigger, refused that cascade as well).

The engine role has no update or delete grant on the log either.
:mod:`erp_compliance.tables` imports this module, so every writer of the
compliance tables has the hooks in place.
"""

from __future__ import annotations

from typing import Final

from erp_core import errors
from erp_core.sdk import WriteEvent, before_write

__all__ = ["MODULE", "refuse_log_rewrite", "refuse_logged_run_delete"]

MODULE: Final = "compliance"
LOG_TABLE: Final = "compliance.anonymization_log"
RUN_TABLE: Final = "compliance.anonymization_run"

#: The message the ``compliance.reject_log_write`` trigger raised.
APPEND_ONLY: Final = "compliance.anonymization_log is append-only"


@before_write(LOG_TABLE, module=MODULE)
async def refuse_log_rewrite(event: WriteEvent) -> None:
    """Refuse any update or delete of an anonymization log row."""
    if event.op in ("update", "delete") or any(c.old is not None for c in event.changes):
        raise errors.ImmutableDocument(APPEND_ONLY)


@before_write(RUN_TABLE, module=MODULE)
async def refuse_logged_run_delete(event: WriteEvent) -> None:
    """Refuse deleting runs whose log rows the foreign key would cascade away."""
    if event.op != "delete":
        return
    run_ids = [change.old["id"] for change in event.changes if change.old is not None]
    if not run_ids:
        return
    logged = await event.connection.fetchval(
        "SELECT count(*) FROM compliance.anonymization_log"
        " WHERE tenant_id = $1 AND run_id = ANY($2::uuid[])",
        event.tenant_id,
        run_ids,
    )
    if logged:
        raise errors.ImmutableDocument(APPEND_ONLY)
