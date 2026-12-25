"""The columns, keys and indexes a table has before its own (ARCHITECTURE.md §6.2).

Until part 3 of issue #365 this shape exists twice: ``core.create_entity_table``
(``db/migrations/0003`` and ``0024``) builds the same table for the kernel
and the ``notes`` example. Change both, or neither. Part 3
removes the database function and this note.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from erp_core.metadata.indexes import bounded_identifier

__all__ = ["add_plain_key", "add_standard_indexes", "plain_columns", "standard_columns"]


def _id_column() -> sa.Column[Any]:
    return sa.Column("id", sa.Uuid, nullable=False, server_default=sa.text("core.uuid_v7()"))


def _tenant_column() -> sa.Column[Any]:
    return sa.Column("tenant_id", sa.Uuid, nullable=False)


def plain_columns(*, own_key: bool) -> list[sa.schema.SchemaItem]:
    """The columns of a table that is no document; ``own_key`` replaces ``id``."""
    return [_tenant_column()] if own_key else [_id_column(), _tenant_column()]


def add_plain_key(table: sa.Table, key: Sequence[str]) -> None:
    """The primary key of a table that is no document.

    It leads with the tenant, so it is also what a composite
    ``(tenant_id, id)`` foreign key references: one index for both.
    """
    table.append_constraint(
        sa.PrimaryKeyConstraint(
            "tenant_id", *(key or ("id",)), name=bounded_identifier(f"{table.name}_pkey")
        )
    )


def standard_columns(table: str, *, is_child: bool) -> list[sa.schema.SchemaItem]:
    """The columns and constraints of every entity table (ARCHITECTURE.md §6.2)."""
    now = sa.text("now()")
    items: list[sa.schema.SchemaItem] = [
        _id_column(),
        _tenant_column(),
        sa.Column("name", sa.Text, nullable=is_child),
        sa.Column("docstatus", sa.SmallInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("workflow_state", sa.Text),
        sa.Column("owner_id", sa.Uuid),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("created_by", sa.Uuid),
        sa.Column("modified_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("modified_by", sa.Uuid),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("custom", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
    ]
    if is_child:
        items += [
            sa.Column("parent_id", sa.Uuid, nullable=False),
            sa.Column("parent_field", sa.Text, nullable=False),
            sa.Column("idx", sa.Integer, nullable=False, server_default=sa.text("0")),
        ]
    items += [
        sa.PrimaryKeyConstraint("id", name=bounded_identifier(f"{table}_pkey")),
        sa.CheckConstraint(
            "docstatus IN (0, 1, 2)", name=bounded_identifier(f"{table}_docstatus_check")
        ),
        sa.CheckConstraint(
            "jsonb_typeof(custom) = 'object'", name=bounded_identifier(f"{table}_custom_check")
        ),
    ]
    if not is_child:
        items.append(
            sa.UniqueConstraint(
                "tenant_id", "name", name=bounded_identifier(f"{table}_tenant_id_name_key")
            )
        )
    return items


def add_standard_indexes(table: sa.Table, *, is_child: bool) -> None:
    """The access paths of every entity table (ADR 0006), and the composite tenant key."""
    name, columns = table.name, table.c
    sa.Index(bounded_identifier(f"ix_{name}_tenant_id"), columns.tenant_id)
    # Unique, so composite (tenant_id, <link>) foreign keys can reference it.
    sa.Index(
        bounded_identifier(f"ix_{name}_tenant_id_id"), columns.tenant_id, columns.id, unique=True
    )
    sa.Index(
        bounded_identifier(f"ix_{name}_tenant_id_modified"),
        columns.tenant_id,
        columns.modified_at.desc(),
        columns.id,
    )
    if is_child:
        sa.Index(
            bounded_identifier(f"ix_{name}_parent"),
            columns.parent_id,
            columns.parent_field,
            columns.idx,
        )
