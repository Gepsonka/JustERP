"""What the stored answers of repeatable requests hold, and how it goes away (issue #550).

The API keeps the answer to a request with an ``Idempotency-Key`` in
``core.idempotency_key``, to give it again when the request is repeated. Such an
answer is a copy of records, so it must not outlive an anonymization of them:

- every answer names the records it holds when it is stored
  (:func:`~erp_core.kernel.erasures.record_name`). Rows are named through their
  document. :data:`~erp_core.kernel.erasures.ANY_RECORD` stands for texts that may
  quote any record, such as the messages of failed bulk items;
- :func:`~erp_core.kernel.record_copies.forget_copies` empties the answers that hold
  anonymized records, and :func:`forget_answers` those of one record. The body
  goes, and so does the fingerprint: it is a hash of the request, and whoever has
  it could try out names. The key stays used, so a repeated request is never
  carried out a second time.

A request notes the number of anonymizations when it claims its key, and stores only
the fact that it went through if there was one since (:func:`may_keep_answer`).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Final
from uuid import UUID

from erp_core.data import raw_write
from erp_core.kernel.erasures import no_erasure_since, record_name
from erp_core.tables import IDEMPOTENCY_KEY

__all__ = [
    "NAMES_ONE_OF",
    "OF_ENTITIES",
    "delete_expired_answers",
    "empty_answers",
    "empty_answers_with_field",
    "forget_answers",
    "may_keep_answer",
    "value_of",
]

#: SQL: the copy names a record of ``$2``. Postgres makes a hash table of the list, once.
#: With a join it may go through all names for every row instead, which takes minutes for
#: thousands of them: what it expects of a table can be far from what is there.
#: Only a plan for this very list has the hash table. A generic plan takes a minute, so this
#: relies on ``statement_cache_size=0``, with which the pools prepare nothing for reuse.
NAMES_ONE_OF: Final = "EXISTS (SELECT 1 FROM unnest(records) AS held WHERE held = ANY($2::text[]))"

#: SQL: the copy names a record of the entities ``$2``, or any record.
OF_ENTITIES: Final = (
    "EXISTS (SELECT 1 FROM unnest(records) AS held"
    " WHERE split_part(held, ':', 1) = ANY($2::text[] || '*'::text))"
)


def value_of(field: str) -> str:
    """A Postgres pattern for a text with a value of ``field``, as JSON or as an error writes it.

    An empty one does not count: every record of the entity has the key.
    """
    if not field.isidentifier():
        raise ValueError(f"{field!r} is not the name of a field")
    return rf"""\m{field}["'\\]*\s*[:=](?!\s*(null|None)\M)"""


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
    return before is not None and await no_erasure_since(
        connection, tenant_id=tenant_id, before=before
    )


async def forget_answers(
    connection: Any, *, tenant_id: UUID, entity_key: str, record_id: UUID
) -> int:
    """Empty the stored answers that hold one record, whose content the caller has replaced."""
    name = record_name(entity_key, record_id)
    return await _empty(connection, tenant_id, "records @> ARRAY[$2::text]", name)


async def empty_answers(connection: Any, *, tenant_id: UUID, names: list[str]) -> int:
    """Empty the stored answers that hold a record of ``names``; their number."""
    return await _empty(connection, tenant_id, NAMES_ONE_OF, names)


async def empty_answers_with_field(
    connection: Any, *, tenant_id: UUID, entities: Collection[str], field: str
) -> int:
    """Empty the stored answers of ``entities`` that have a value under ``field``."""
    return await _empty(
        connection,
        tenant_id,
        f"{OF_ENTITIES} AND response_body::text ~ $3",
        list(entities),
        value_of(field),
    )


async def _empty(connection: Any, tenant_id: UUID, condition: str, *arguments: Any) -> int:
    # One order for everybody who empties several: two of them could wait for each other.
    held = await connection.fetch(
        "SELECT key FROM core.idempotency_key"  # noqa: S608 fixed conditions
        f" WHERE tenant_id = $1 AND response_body IS NOT NULL AND {condition}"
        " ORDER BY user_id, key FOR UPDATE",
        tenant_id,
        *arguments,
    )
    if held:
        await raw_write(
            connection,
            IDEMPOTENCY_KEY,
            "UPDATE core.idempotency_key SET response_body = NULL, fingerprint = NULL"  # noqa: S608
            f" WHERE tenant_id = $1 AND response_body IS NOT NULL AND {condition}",
            tenant_id,
            *arguments,
            op="update",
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
