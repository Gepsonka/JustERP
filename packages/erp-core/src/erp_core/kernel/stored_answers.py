"""What the stored answers of repeatable requests hold, and how it goes away (issue #550).

The API keeps the answer to a request with an ``Idempotency-Key`` in
``core.idempotency_key``, to give it again when the request is repeated. Such an
answer is a copy of records, so it must not outlive an anonymization of them:

- every answer names the records it holds when it is stored (:func:`record_name`).
  Rows are named through their document. :data:`ANY_RECORD` stands for texts that
  may quote any record, such as the messages of failed bulk items;
- :func:`forget_answers` empties the answers that hold given records. The body
  goes, and so does the fingerprint: it is a hash of the request, and whoever has
  it could try out names. The key stays used, so a repeated request is never
  carried out a second time.

**Requests under way.** A request may read a record before an anonymization and
store its answer after it. :func:`forget_erased_answers` therefore counts the
tenant's anonymizations in ``core.tenant.erasures``. A request notes the count
when it claims its key (:func:`erasures_so_far`) and compares it when it stores
the answer (:func:`may_keep_answer`). If there was an anonymization in between,
or one is at this point right now, only the fact that the request went through is
stored. Nobody waits for the anonymization: the request skips a locked count, and
the anonymization waits only for requests that are about to commit.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Final
from uuid import UUID

from erp_core.data import Increment, InRows, raw_write, update, update_where
from erp_core.kernel.record_locks import documents_of
from erp_core.tables import IDEMPOTENCY_KEY, TENANT

__all__ = [
    "ANY_RECORD",
    "delete_expired_answers",
    "erasures_so_far",
    "forget_answers",
    "forget_erased_answers",
    "may_keep_answer",
    "record_name",
]

#: Names every record, for an answer with texts that may quote any of them.
ANY_RECORD: Final = "*"

_KEYS_PER_UPDATE: Final = 1000


def record_name(entity_key: str, record_id: UUID | str) -> str:
    """How a stored answer names a record."""
    return f"{entity_key}:{record_id}"


async def erasures_so_far(connection: Any, *, tenant_id: UUID) -> int:
    """How many anonymizations the tenant has had; read it before any record."""
    return int(
        await connection.fetchval("SELECT erasures FROM core.tenant WHERE id = $1", tenant_id)
    )


async def may_keep_answer(connection: Any, *, tenant_id: UUID, user_id: UUID, key: str) -> bool:
    """Whether no anonymization came between the claim of ``key`` and now.

    From here to the end of the transaction, the next one waits for it.
    """
    before = await connection.fetchval(
        "SELECT erasures_before FROM core.idempotency_key"
        " WHERE tenant_id = $1 AND user_id = $2 AND key = $3",
        tenant_id,
        user_id,
        key,
    )
    now = await connection.fetchval(
        "SELECT erasures FROM core.tenant WHERE id = $1 FOR SHARE SKIP LOCKED", tenant_id
    )
    return now is not None and now == before


async def forget_erased_answers(
    connection: Any, *, tenant_id: UUID, records: Mapping[str, Collection[UUID]]
) -> int:
    """Empty the stored answers that hold ``records`` (ids by entity), which were anonymized.

    Call it in the transaction of the anonymization, after its last change to a
    record and as late as possible: requests that store an answer from here to
    the commit keep none. Everybody's answers go, also those that hold other
    records too. Returns their number.
    """
    await update(connection, TENANT, tenant_id, {"erasures": Increment(1)})
    documents = await documents_of(connection, tenant_id=tenant_id, records=records)
    names = [record_name(entity, item) for entity, ids in documents.items() for item in ids]
    return await _forget(connection, tenant_id, [*names, ANY_RECORD])


async def forget_answers(
    connection: Any, *, tenant_id: UUID, entity_key: str, record_id: UUID
) -> int:
    """Empty the stored answers that hold one record, whose content the caller has replaced."""
    return await _forget(connection, tenant_id, [record_name(entity_key, record_id)])


async def _forget(connection: Any, tenant_id: UUID, names: list[str]) -> int:
    # One order for everybody who empties several: two of them could wait for each other.
    held = await connection.fetch(
        "SELECT user_id, key FROM core.idempotency_key"
        " WHERE tenant_id = $1 AND records && $2::text[] AND response_body IS NOT NULL"
        " ORDER BY user_id, key FOR UPDATE",
        tenant_id,
        names,
    )
    keys = [(row["user_id"], row["key"]) for row in held]
    for start in range(0, len(keys), _KEYS_PER_UPDATE):
        await update_where(
            connection,
            IDEMPOTENCY_KEY,
            {"response_body": None, "fingerprint": None},
            {("user_id", "key"): InRows(keys[start : start + _KEYS_PER_UPDATE])},
            tenant_id=tenant_id,
        )
    return len(held)


async def delete_expired_answers(connection: Any, *, limit: int) -> int:
    """Delete up to ``limit`` expired keys of all tenants; the number deleted.

    Oldest first. A key that somebody is using is left for the next time.
    """
    rows = await raw_write(
        connection,
        IDEMPOTENCY_KEY,
        "WITH expired AS ("
        " SELECT tenant_id, user_id, key FROM core.idempotency_key"
        " WHERE expires_at <= now() ORDER BY expires_at LIMIT $1 FOR UPDATE SKIP LOCKED)"
        " DELETE FROM core.idempotency_key AS k USING expired AS e"
        " WHERE k.tenant_id = e.tenant_id AND k.user_id = e.user_id AND k.key = e.key"
        " RETURNING k.key",
        limit,
        op="delete",
        all_tenants=True,
    )
    return len(rows)
