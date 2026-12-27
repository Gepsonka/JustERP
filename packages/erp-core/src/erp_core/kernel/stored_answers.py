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

from erp_core.data import InRows, raw_write, update_where
from erp_core.kernel.erasures import no_erasure_since, record_name
from erp_core.tables import IDEMPOTENCY_KEY

__all__ = [
    "OF_ENTITIES",
    "delete_expired_answers",
    "empty_answers",
    "empty_answers_with_field",
    "forget_answers",
    "may_keep_answer",
    "value_of",
]

#: SQL: the copy names a record of the entities ``$2``, or any record.
OF_ENTITIES: Final = (
    "EXISTS (SELECT 1 FROM unnest(records) AS held"
    " WHERE split_part(held, ':', 1) = ANY($2::text[] || '*'::text))"
)

_KEYS_PER_UPDATE: Final = 1000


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
    # A join: looking up thousands of names in the index takes half a minute.
    return await _empty(
        connection,
        tenant_id,
        "(user_id, key) IN (SELECT answer.user_id, answer.key FROM core.idempotency_key AS answer"
        " CROSS JOIN LATERAL unnest(answer.records) AS held"
        " JOIN unnest($2::text[]) AS name ON name = held WHERE answer.tenant_id = $1)",
        names,
    )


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
        "SELECT user_id, key FROM core.idempotency_key"  # noqa: S608 fixed conditions
        f" WHERE tenant_id = $1 AND response_body IS NOT NULL AND {condition}"
        " ORDER BY user_id, key FOR UPDATE",
        tenant_id,
        *arguments,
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
