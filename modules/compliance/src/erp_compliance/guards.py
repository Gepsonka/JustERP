"""The anonymization log is append-only: compliance write hooks (issue #357).

``compliance.anonymization_log`` audits every anonymization run (who,
when, scope, entity, counts, field names). It used to be guarded by the
``compliance.reject_log_write`` trigger; this compliance-owned
before-write hook holds the same rule on every write through the engine's
write layer (:mod:`erp_core.data.writes`), with the trigger's message:

- a log row is never updated or deleted.

The engine role has no update or delete grant on the log either. A log
row also goes when its run is deleted (the foreign key cascades, past the
write layer); nothing deletes runs but a tenant's deletion. A guard on
the run table would make every write to it lock its rows ``FOR UPDATE``
(the layer's pre-read for hooked tables), which conflicts with the
foreign-key share lock a log insert holds while the run is updated from
the side channel, so there is none.
:mod:`erp_compliance.tables` imports this module, so every writer of the
log has the hook in place.
"""

from __future__ import annotations

from typing import Final

from erp_core import errors
from erp_core.sdk import WriteEvent, before_write

__all__ = ["MODULE", "refuse_log_rewrite"]

MODULE: Final = "compliance"
LOG_TABLE: Final = "compliance.anonymization_log"

#: The message the ``compliance.reject_log_write`` trigger raised.
APPEND_ONLY: Final = "compliance.anonymization_log is append-only"


@before_write(LOG_TABLE, module=MODULE)
async def refuse_log_rewrite(event: WriteEvent) -> None:
    """Refuse any update or delete of an anonymization log row."""
    if event.op in ("update", "delete") or any(c.old is not None for c in event.changes):
        raise errors.ImmutableDocument(APPEND_ONLY)
