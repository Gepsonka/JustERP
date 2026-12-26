"""``audit``: the append-only change log (ARCHITECTURE.md §19)."""

from __future__ import annotations

import sqlalchemy as sa

from erp_core.kernel.schema.base import (
    KERNEL_METADATA,
    id_column,
    json_object,
    tenant_column,
    timestamp,
)

#: Partitioned by month on ``created_at``, which therefore is part of the key.
#: ``db/migrations/0003_audit_partitions.sql`` creates the first partitions and
#: the worker's ``audit.maintenance`` job the later ones; both give them no
#: rule of their own. ``document_id`` is NULL for rows without a single ``id``;
#: ``request_id`` names the API request.
sa.Table(
    "change_log",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("entity", sa.Text, nullable=False),
    sa.Column("document_id", sa.Uuid),
    sa.Column("action", sa.Text, nullable=False),
    json_object("diff"),
    sa.Column("actor", sa.Uuid),
    sa.Column("request_id", sa.Text),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("id", "created_at"),
    sa.Index("ix_change_log_tenant_doc", "tenant_id", "document_id"),
    sa.Index(
        "ix_change_log_timeline",
        "tenant_id",
        "entity",
        "document_id",
        sa.text("created_at DESC"),
        sa.text("id DESC"),
    ),
    schema="audit",
    postgresql_partition_by="RANGE (created_at)",
)
