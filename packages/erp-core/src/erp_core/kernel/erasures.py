"""How copies of records are named, and how a tenant's anonymizations are counted.

Events, stored answers, webhook deliveries and the like hold copies of records.
Each names the records it holds (:func:`record_name`), so that an anonymization
finds it (:mod:`erp_core.kernel.record_copies`).

**Work under way.** A request or an event handler may read a record before an
anonymization and store its copy after it. ``core.tenant_erasures`` counts the
anonymizations of a tenant. Whoever makes a copy notes the count first
(:func:`erasures_so_far`) and asks at the end whether it still holds
(:func:`no_erasure_since`). Nobody waits for an anonymization this way, and an
anonymization waits only for transactions that are about to commit.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from erp_core.data.writes import Increment, upsert
from erp_core.tables import TENANT_ERASURES

__all__ = ["ANY_RECORD", "count_erasure", "erasures_so_far", "no_erasure_since", "record_name"]

#: Names every record, for a copy with texts that may quote any of them.
ANY_RECORD: Final = "*"

_HAS_ROW: Final = (
    "SELECT e.tenant_id IS NOT NULL FROM core.tenant AS t"
    " LEFT JOIN core.tenant_erasures AS e ON e.tenant_id = t.id WHERE t.id = $1"
)


def record_name(entity_key: str, record_id: UUID | str) -> str:
    """How a copy names a record it holds."""
    return f"{entity_key}:{record_id}"


async def erasures_so_far(connection: Any, *, tenant_id: UUID) -> int:
    """How many anonymizations the tenant has had; read it before any record."""
    count = await connection.fetchval(
        "SELECT erasures FROM core.tenant_erasures WHERE tenant_id = $1", tenant_id
    )
    return int(count or 0)


async def no_erasure_since(connection: Any, *, tenant_id: UUID, before: int) -> bool:
    """Whether the count is still ``before`` and no anonymization is at this point right now.

    Ask as late as possible: from here to the end of the transaction, the next
    anonymization waits for it.
    """
    sql = "SELECT erasures FROM core.tenant_erasures WHERE tenant_id = $1 FOR SHARE SKIP LOCKED"
    now = await connection.fetchval(sql, tenant_id)
    if now is None:
        has_row = await connection.fetchval(_HAS_ROW, tenant_id)
        if has_row is None:
            return before == 0  # no such tenant: nobody can anonymize there
        if not has_row:
            # A new tenant gets its row with the tenant. Without one, a first
            # anonymization under way cannot be seen; writing the row waits for it.
            await upsert(
                connection, TENANT_ERASURES, {}, conflict=["tenant_id"], tenant_id=tenant_id
            )
            now = await connection.fetchval(sql, tenant_id)
    return now is not None and now == before


async def count_erasure(connection: Any, *, tenant_id: UUID) -> None:
    """Raise the count: from here to the commit, nobody stores a copy made before."""
    await upsert(
        connection,
        TENANT_ERASURES,
        {"erasures": 1},
        conflict=["tenant_id"],
        update={"erasures": Increment(1)},
        tenant_id=tenant_id,
    )
