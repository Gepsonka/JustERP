"""How copies of records are named, and how a tenant's anonymizations are counted.

Events, stored answers, webhook deliveries and the like hold copies of records.
Each names the records it holds (:func:`record_name`), so that an anonymization
finds it (:mod:`erp_core.kernel.record_copies`).

**Work under way.** A request or an event handler may read a record before an
anonymization and store its copy after it. ``core.tenant.erasures`` counts the
anonymizations of a tenant. Whoever makes a copy notes the count first
(:func:`erasures_so_far`) and asks at the end whether it still holds
(:func:`no_erasure_since`). Nobody waits for an anonymization this way, and an
anonymization waits only for transactions that are about to commit.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

__all__ = ["ANY_RECORD", "erasures_so_far", "no_erasure_since", "record_name"]

#: Names every record, for a copy with texts that may quote any of them.
ANY_RECORD: Final = "*"


def record_name(entity_key: str, record_id: UUID | str) -> str:
    """How a copy names a record it holds."""
    return f"{entity_key}:{record_id}"


async def erasures_so_far(connection: Any, *, tenant_id: UUID) -> int:
    """How many anonymizations the tenant has had; read it before any record."""
    return int(
        await connection.fetchval("SELECT erasures FROM core.tenant WHERE id = $1", tenant_id)
    )


async def no_erasure_since(connection: Any, *, tenant_id: UUID, before: int) -> bool:
    """Whether the count is still ``before`` and no anonymization is at this point right now.

    Ask as late as possible: from here to the end of the transaction, the next
    anonymization waits for it.
    """
    now = await connection.fetchval(
        "SELECT erasures FROM core.tenant WHERE id = $1 FOR SHARE SKIP LOCKED", tenant_id
    )
    return now is not None and now == before
