"""Entities made in the app: their definitions and their records (ADR 0016).

A company's administrators make these entities, so nothing here changes the
DDL. The definitions belong to a company and are not in ``meta.entity``; the
records of all of them share :data:`RECORD_TABLE`, and the rows of their child
tables :data:`ROW_TABLE`.
"""

from __future__ import annotations

from typing import Final

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from erp_core.kernel.schema.base import (
    KERNEL_METADATA,
    flag,
    foreign_key,
    id_column,
    json_object,
    tenant_column,
    tenant_key,
    timestamp,
    user_key,
)
from erp_core.kernel.schema.standard import standard_columns

__all__ = ["COPY_COLUMNS", "PARTITIONS", "RECORD_TABLE", "ROW_TABLE", "SHARED_TABLES", "copy_kind"]

#: How many partitions the shared tables have. ``db/migrations/0016_records.sql``
#: makes them, and changing the number means rewriting the tables.
PARTITIONS: Final = 32

RECORD_TABLE: Final = "core.record"
ROW_TABLE: Final = "core.record_row"

#: The tables that many entities share, so a statement names the entity too.
SHARED_TABLES: Final = frozenset({RECORD_TABLE, ROW_TABLE})

#: The columns that hold typed copies of values in ``custom``, by kind. A field
#: that lists filter or sort by gets one; ``meta.custom_entity_copy`` says which.
#: More of them are a migration that adds empty columns.
_COPY_KINDS: Final[dict[str, tuple[type[sa.types.TypeEngine[object]], int]]] = {
    "text": (sa.Text, 8),
    "number": (sa.Numeric, 6),
    "date": (sa.Date, 4),
    "moment": (sa.DateTime, 2),
    "link": (sa.Uuid, 8),
    "unique": (sa.Text, 3),
}
COPY_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    kind: tuple(f"{kind}_{number}" for number in range(1, count + 1))
    for kind, (_type, count) in _COPY_KINDS.items()
}


def copy_kind(column: str) -> str:
    """The kind of a copy column: ``number`` for ``number_3``."""
    return column.rpartition("_")[0]


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------
#: One entity that a company made. ``draft`` is what administrators work on,
#: with a version like a record's; ``applied_version`` is the version in use,
#: NULL before the first one is applied.
sa.Table(
    "custom_entity",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("key", sa.Text, nullable=False),
    sa.Column("draft", postgresql.JSONB),
    json_object("draft_permissions", default="[]"),
    sa.Column("draft_version", sa.Integer, nullable=False, server_default=sa.text("1")),
    timestamp("draft_modified_at"),
    sa.Column("draft_modified_by", sa.Uuid),
    sa.Column("applied_version", sa.Integer),
    timestamp("created_at"),
    sa.Column("created_by", sa.Uuid),
    sa.PrimaryKeyConstraint("tenant_id", "id"),
    sa.UniqueConstraint("tenant_id", "key", name="uq_custom_entity_tenant_key"),
    sa.CheckConstraint("key ~ '^custom[.][A-Z][A-Za-z0-9]*$'", name="key"),
    tenant_key(),
    user_key("draft_modified_by"),
    user_key("created_by"),
    schema="meta",
)

#: Every definition that was applied. They stay, so an older one can be applied
#: again. ``id`` names this very content: a version that is rolled back leaves its
#: number to the next one.
sa.Table(
    "custom_entity_version",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("entity_id", sa.Uuid, nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("definition", postgresql.JSONB, nullable=False),
    json_object("permissions", default="[]"),
    timestamp("applied_at"),
    sa.Column("applied_by", sa.Uuid),
    sa.PrimaryKeyConstraint("tenant_id", "entity_id", "version"),
    tenant_key(),
    foreign_key(
        ["tenant_id", "entity_id"],
        "meta.custom_entity",
        ("tenant_id", "id"),
        on_delete="CASCADE",
    ),
    user_key("applied_by"),
    schema="meta",
)

#: Which field has which copy column. A child table is an entity of its own, with
#: copies in :data:`ROW_TABLE`. Writes fill a copy from the moment it is here; a
#: filter uses it only when it ``is_complete``, that is, older records have it too.
sa.Table(
    "custom_entity_copy",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("entity_id", sa.Uuid, nullable=False),
    sa.Column("column_name", sa.Text, nullable=False),
    sa.Column("fieldname", sa.Text, nullable=False),
    sa.Column("value_type", sa.Text, nullable=False),
    flag("is_complete"),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("tenant_id", "entity_id", "column_name"),
    tenant_key(),
    foreign_key(
        ["tenant_id", "entity_id"],
        "meta.custom_entity",
        ("tenant_id", "id"),
        on_delete="CASCADE",
    ),
    schema="meta",
)


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------
def _shared_table(name: str, *, is_child: bool) -> sa.Table:
    """A table with the records of many entities, partitioned by company.

    The key leads with the company, as a partitioned table demands, and every
    index with the company and the entity.
    """
    standard = [
        item
        for item in standard_columns(name, is_child=is_child)
        if isinstance(item, sa.Column)
    ]
    copies = [
        sa.Column(column, sa.DateTime(timezone=True) if type_ is sa.DateTime else type_())
        for kind, (type_, _count) in _COPY_KINDS.items()
        for column in COPY_COLUMNS[kind]
    ]
    table = sa.Table(
        name,
        KERNEL_METADATA,
        *standard,
        sa.Column("entity_id", sa.Uuid, nullable=False),
        *copies,
        sa.PrimaryKeyConstraint("tenant_id", "id"),
        sa.CheckConstraint("docstatus IN (0, 1, 2)", name="docstatus"),
        sa.CheckConstraint("jsonb_typeof(custom) = 'object'", name="custom"),
        tenant_key(),
        foreign_key(
            ["tenant_id", "entity_id"],
            "meta.custom_entity",
            ("tenant_id", "id"),
            on_delete="NO ACTION",
        ),
        schema="core",
        postgresql_partition_by="HASH (tenant_id)",
        info={"partitions": PARTITIONS},
    )
    column = table.c
    owner = (column.tenant_id, column.entity_id)
    if is_child:
        sa.Index(f"ix_{name}_parent", *owner, column.parent_id, column.parent_field, column.idx)
    else:
        sa.Index(f"ux_{name}_name", *owner, column.name, unique=True)
        sa.Index(
            f"ix_{name}_modified",
            *owner,
            column.modified_at.desc(),
            column.id,
            postgresql_where=column.deleted_at.is_(None),
        )
    for copy in copies:
        value = column[copy.name]
        if copy_kind(copy.name) == "unique":
            sa.Index(
                f"ux_{name}_{copy.name}",
                *owner,
                value,
                unique=True,
                postgresql_where=column.deleted_at.is_(None),
            )
        else:
            sa.Index(
                f"ix_{name}_{copy.name}",
                *owner,
                value,
                column.id,
                postgresql_where=value.is_not(None),
            )
    return table


_shared_table("record", is_child=False)
_shared_table("record_row", is_child=True)
