"""``events``: the outbox and what the worker records about handlers (ARCHITECTURE.md §13)."""

from __future__ import annotations

import sqlalchemy as sa

from erp_core.kernel.schema.base import (
    KERNEL_METADATA,
    id_column,
    json_object,
    tenant_column,
    text_list,
    timestamp,
)

#: Events are written with the change they report; the dispatcher stamps them.
#: ``records`` names what the payload holds (``crm.Customer:<id>``). When it is
#: emptied, ``emptied_at`` says so (:mod:`erp_core.kernel.record_copies`).
sa.Table(
    "outbox",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("event_type", sa.Text, nullable=False),
    sa.Column("entity_key", sa.Text),
    sa.Column("document_id", sa.Uuid),
    json_object("payload"),
    text_list("records"),
    timestamp("emptied_at", now=False),
    timestamp("created_at"),
    timestamp("dispatched_at", now=False),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_outbox_pending", "created_at", postgresql_where=sa.text("dispatched_at IS NULL")),
    sa.Index("ix_outbox_tenant_doc", "tenant_id", "document_id"),
    schema="events",
)

#: One row per event and handler: a handler runs once.
sa.Table(
    "handler_deliveries",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("handler", sa.Text, nullable=False),
    sa.Column("event_id", sa.Uuid, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("1")),
    timestamp("first_seen_at"),
    timestamp("finished_at", now=False),
    sa.PrimaryKeyConstraint("tenant_id", "handler", "event_id"),
    sa.CheckConstraint("attempts >= 1", name="attempts_positive"),
    sa.CheckConstraint("char_length(handler) BETWEEN 1 AND 300", name="handler_length"),
    sa.Index("ix_handler_deliveries_tenant_id_finished_at", "tenant_id", "finished_at"),
    schema="events",
)

#: Messages that failed for good, from any queue: a letter that cannot be filed
#: leaves its message in the queue, which delivers it for ever. ``records`` names
#: what the error may quote.
sa.Table(
    "dead_letters",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("queue", sa.Text, nullable=False),
    sa.Column("handler", sa.Text, nullable=False),
    sa.Column("event_id", sa.Uuid),
    json_object("message"),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("1")),
    sa.Column("last_error", sa.Text, nullable=False),
    text_list("records"),
    timestamp("emptied_at", now=False),
    timestamp("failed_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.CheckConstraint("char_length(handler) BETWEEN 1 AND 300", name="handler_length"),
    sa.CheckConstraint("jsonb_typeof(message) = 'object'", name="message_object"),
    sa.CheckConstraint("attempts >= 1", name="attempts_positive"),
    sa.CheckConstraint("char_length(last_error) <= 5000", name="last_error_length"),
    sa.Index("ix_dead_letters_tenant_id_failed_at", "tenant_id", sa.text("failed_at DESC")),
    schema="events",
)

#: When each schedule last ran, per tenant.
sa.Table(
    "schedule_state",
    KERNEL_METADATA,
    sa.Column("schedule", sa.Text, nullable=False),
    tenant_column(),
    timestamp("last_enqueued_at", now=False),
    sa.PrimaryKeyConstraint("schedule", "tenant_id"),
    sa.CheckConstraint("char_length(schedule) BETWEEN 1 AND 300", name="schedule_length"),
    sa.Index("ix_schedule_state_tenant_id", "tenant_id"),
    schema="events",
)
