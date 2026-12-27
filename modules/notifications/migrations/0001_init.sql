-- notifications: init
--
-- Generated from modules/notifications/metadata by `erp db revision notifications`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS notifications;

CREATE TABLE notifications.notification (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    template TEXT NOT NULL,
    subject TEXT NOT NULL,
    body_text TEXT NOT NULL,
    body_html TEXT,
    link_entity TEXT,
    link_id UUID,
    link_page TEXT,
    read_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT notification_pkey PRIMARY KEY (tenant_id, id)
);

CREATE TABLE notifications.notification_email (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    notification_id UUID,
    to_user_id UUID NOT NULL,
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body_text TEXT NOT NULL,
    body_html TEXT,
    status TEXT DEFAULT 'queued' NOT NULL,
    attempts BIGINT DEFAULT 0 NOT NULL,
    last_error TEXT,
    next_attempt_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT notification_email_pkey PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_notification_email_status CHECK (status IN ('queued', 'sent', 'failed', 'dead'))
);

CREATE TABLE notifications.notification_template (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    name TEXT NOT NULL,
    docstatus SMALLINT DEFAULT 0 NOT NULL,
    workflow_state TEXT,
    owner_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID,
    modified_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    modified_by UUID,
    version INTEGER DEFAULT 1 NOT NULL,
    custom JSONB DEFAULT '{}' NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    template_key TEXT NOT NULL,
    subject TEXT NOT NULL,
    body_text TEXT NOT NULL,
    body_html TEXT,
    channels TEXT[] DEFAULT ARRAY['in_app']::TEXT[] NOT NULL,
    link_entity TEXT,
    CONSTRAINT notification_template_pkey PRIMARY KEY (id),
    CONSTRAINT notification_template_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT notification_template_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT notification_template_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_notification_inbox ON notifications.notification (tenant_id, user_id, created_at DESC, id DESC);

CREATE INDEX ix_notification_unread ON notifications.notification (tenant_id, user_id) WHERE read_at IS NULL;

CREATE INDEX ix_notification_email_notification_id_fk ON notifications.notification_email (tenant_id, notification_id, id);

CREATE INDEX ix_notification_email_outbox ON notifications.notification_email (tenant_id, status, next_attempt_at, id);

CREATE INDEX ix_notification_template_tenant_id ON notifications.notification_template (tenant_id);

CREATE UNIQUE INDEX ix_notification_template_tenant_id_id ON notifications.notification_template (tenant_id, id);

CREATE INDEX ix_notification_template_tenant_id_modified ON notifications.notification_template (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_notification_template_key ON notifications.notification_template (tenant_id, template_key);

ALTER TABLE notifications.notification_email ADD CONSTRAINT fk_notification_email_notification_id FOREIGN KEY(tenant_id, notification_id) REFERENCES notifications.notification (tenant_id, id) ON DELETE SET NULL (notification_id);
