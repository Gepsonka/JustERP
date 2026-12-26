-- webhooks: init
--
-- Generated from modules/webhooks/metadata by `erp db revision webhooks`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS webhooks;

CREATE TABLE webhooks.delivery_log (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    subscription_id UUID NOT NULL,
    event_id UUID NOT NULL,
    delivery_id UUID NOT NULL,
    event_type TEXT NOT NULL,
    payload JSONB DEFAULT '{}' NOT NULL,
    status TEXT DEFAULT 'pending' NOT NULL,
    attempts BIGINT DEFAULT 0 NOT NULL,
    next_attempt_at TIMESTAMP WITH TIME ZONE,
    last_status_code BIGINT,
    last_error TEXT,
    last_response TEXT,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT delivery_log_pkey PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_delivery_log_attempts CHECK (attempts >= 0),
    CONSTRAINT ck_delivery_log_status CHECK (status IN ('pending', 'failed', 'succeeded', 'dead'))
);

CREATE TABLE webhooks.webhook_secret (
    tenant_id UUID NOT NULL,
    subscription_id UUID NOT NULL,
    secret_cipher TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    rotated_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT webhook_secret_pkey PRIMARY KEY (tenant_id, subscription_id)
);

CREATE TABLE webhooks.webhook_subscription (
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
    title TEXT NOT NULL,
    target_url TEXT NOT NULL,
    event_types TEXT[] DEFAULT ARRAY[]::TEXT[] NOT NULL,
    active BOOLEAN DEFAULT TRUE NOT NULL,
    CONSTRAINT webhook_subscription_pkey PRIMARY KEY (id),
    CONSTRAINT webhook_subscription_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT webhook_subscription_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT webhook_subscription_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_delivery_log_retry ON webhooks.delivery_log (tenant_id, status, next_attempt_at) WHERE status IN ('pending', 'failed');

CREATE INDEX ix_delivery_log_subscription ON webhooks.delivery_log (tenant_id, subscription_id, created_at DESC, delivery_id DESC);

CREATE UNIQUE INDEX uq_delivery_log_delivery_id ON webhooks.delivery_log (tenant_id, delivery_id);

CREATE UNIQUE INDEX uq_delivery_log_subscription_event ON webhooks.delivery_log (tenant_id, subscription_id, event_id);

CREATE INDEX ix_webhook_subscription_tenant_id ON webhooks.webhook_subscription (tenant_id);

CREATE UNIQUE INDEX ix_webhook_subscription_tenant_id_id ON webhooks.webhook_subscription (tenant_id, id);

CREATE INDEX ix_webhook_subscription_tenant_id_modified ON webhooks.webhook_subscription (tenant_id, modified_at DESC, id);

ALTER TABLE webhooks.webhook_secret ADD CONSTRAINT fk_webhook_secret_subscription_id FOREIGN KEY(tenant_id, subscription_id) REFERENCES webhooks.webhook_subscription (tenant_id, id) ON DELETE CASCADE;
