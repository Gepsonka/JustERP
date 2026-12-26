-- purchasing: approval limit
--
-- Generated from modules/purchasing/metadata by `erp db revision purchasing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE TABLE purchasing.purchasing_settings (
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
    approval_limit NUMERIC DEFAULT 100000 NOT NULL,
    rate_tolerance_percent NUMERIC DEFAULT 10 NOT NULL,
    CONSTRAINT purchasing_settings_pkey PRIMARY KEY (id),
    CONSTRAINT ck_purchasing_settings_approval_limit_finite CHECK (approval_limit > '-Infinity' AND approval_limit < 'Infinity'),
    CONSTRAINT ck_purchasing_settings_rate_tolerance_percent_finite CHECK (rate_tolerance_percent > '-Infinity' AND rate_tolerance_percent < 'Infinity'),
    CONSTRAINT purchasing_settings_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchasing_settings_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT purchasing_settings_tenant_id_name_key UNIQUE (tenant_id, name)
);

ALTER TABLE purchasing.purchase_order ADD COLUMN exchange_rate NUMERIC;

ALTER TABLE purchasing.purchase_order ADD COLUMN approval_limit_cents BIGINT;

ALTER TABLE purchasing.purchase_order ADD CONSTRAINT ck_purchase_order_exchange_rate_finite CHECK (exchange_rate > '-Infinity' AND exchange_rate < 'Infinity');

CREATE INDEX ix_purchasing_settings_tenant_id ON purchasing.purchasing_settings (tenant_id);

CREATE UNIQUE INDEX ix_purchasing_settings_tenant_id_id ON purchasing.purchasing_settings (tenant_id, id);

CREATE INDEX ix_purchasing_settings_tenant_id_modified ON purchasing.purchasing_settings (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_purchasing_settings_singleton_tenant ON purchasing.purchasing_settings (tenant_id);
