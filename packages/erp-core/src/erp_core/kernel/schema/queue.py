"""``queue``: the registry and one pair of tables per queue (ARCHITECTURE.md §13.3).

A table pair per queue, not one table with a queue column: the engine
component may then send to its queues only, and no table is shared by every
consumer. The operations are in :mod:`erp_core.queue`.
"""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from erp_core.kernel.schema.base import KERNEL_METADATA, timestamp

__all__ = ["KERNEL_QUEUES", "queue_tables"]

#: The queues every installation has (``db/migrations/0004_seed.sql`` registers them).
KERNEL_QUEUES: Final = ("default", "long", "events", "webhooks")

#: At most 47 characters, so the ``q_`` and ``a_`` tables' names, and those of
#: their constraints, stay under Postgres's 63 bytes.
sa.Table(
    "queues",
    KERNEL_METADATA,
    sa.Column("name", sa.Text, nullable=False),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("name"),
    sa.CheckConstraint(
        "name ~ '^[a-zA-Z_][a-zA-Z0-9_]*$' AND char_length(name) <= 47", name="name_format"
    ),
    schema="queue",
)

#: When a tenant last got a place on a queue that shares its places out
#: (:func:`erp_core.queue.claim_in_turn`). Without a foreign key: a message of a
#: deleted tenant must not stop the queue.
sa.Table(
    "turns",
    KERNEL_METADATA,
    sa.Column("queue", sa.Text, nullable=False),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    timestamp("started_at"),
    sa.PrimaryKeyConstraint("queue", "tenant_id"),
    schema="queue",
)


def queue_tables(name: str, metadata: sa.MetaData | None = None) -> tuple[sa.Table, sa.Table]:
    """The message and archive tables of the queue ``name`` (on their own metadata by default)."""
    if metadata is None:
        metadata = sa.MetaData(naming_convention=KERNEL_METADATA.naming_convention)

    def columns(key: sa.Column[Any], *extra: sa.Column[Any]) -> list[sa.schema.SchemaItem]:
        return [
            key,
            sa.Column("read_ct", sa.Integer, nullable=False, server_default=sa.text("0")),
            timestamp("enqueued_at"),
            *extra,
            sa.Column("vt", sa.DateTime(timezone=True), nullable=False),
            sa.Column("message", postgresql.JSONB),
            sa.PrimaryKeyConstraint("msg_id"),
        ]

    messages = sa.Table(
        f"q_{name}",
        metadata,
        *columns(sa.Column("msg_id", sa.BigInteger, sa.Identity(always=True), nullable=False)),
        schema="queue",
    )
    archived = sa.Table(
        f"a_{name}",
        metadata,
        *columns(
            sa.Column("msg_id", sa.BigInteger, nullable=False, autoincrement=False),
            timestamp("archived_at"),
        ),
        schema="queue",
    )
    return messages, archived


for _name in KERNEL_QUEUES:
    queue_tables(_name, KERNEL_METADATA)
