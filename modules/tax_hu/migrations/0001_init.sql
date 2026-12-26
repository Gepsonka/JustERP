-- tax_hu: init
--
-- Generated from modules/tax_hu/metadata by `erp db revision tax_hu`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS tax_hu;

CREATE TABLE tax_hu.tax_category (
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
    code TEXT NOT NULL,
    treatment TEXT DEFAULT 'vat' NOT NULL,
    exemption_reason TEXT,
    active BOOLEAN DEFAULT TRUE NOT NULL,
    is_system BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT tax_category_pkey PRIMARY KEY (id),
    CONSTRAINT ck_tax_category_treatment CHECK (treatment IN ('vat', 'exempt', 'reverse_charge', 'intra_eu', 'export')),
    CONSTRAINT tax_category_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT tax_category_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT tax_category_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE tax_hu.tax_rate (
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
    code TEXT NOT NULL,
    category UUID NOT NULL,
    rate NUMERIC DEFAULT 0 NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE,
    active BOOLEAN DEFAULT TRUE NOT NULL,
    is_system BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT tax_rate_pkey PRIMARY KEY (id),
    CONSTRAINT ck_tax_rate_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_tax_rate_validity CHECK (valid_to IS NULL OR valid_to >= valid_from),
    CONSTRAINT ck_tax_rate_value CHECK (rate >= 0 AND rate <= 100),
    CONSTRAINT tax_rate_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT tax_rate_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT tax_rate_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE tax_hu.tax_settings (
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
    default_category TEXT DEFAULT 'standard' NOT NULL,
    allow_line_override BOOLEAN DEFAULT TRUE NOT NULL,
    output_tax_account UUID,
    input_tax_account UUID,
    CONSTRAINT tax_settings_pkey PRIMARY KEY (id),
    CONSTRAINT tax_settings_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT tax_settings_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT tax_settings_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_tax_category_tenant_id ON tax_hu.tax_category (tenant_id);

CREATE UNIQUE INDEX ix_tax_category_tenant_id_id ON tax_hu.tax_category (tenant_id, id);

CREATE INDEX ix_tax_category_tenant_id_modified ON tax_hu.tax_category (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_tax_hu_category_code ON tax_hu.tax_category (tenant_id, (lower(code)));

CREATE INDEX ix_tax_hu_rate_lookup ON tax_hu.tax_rate (tenant_id, category, valid_from DESC) WHERE active AND deleted_at IS NULL;

CREATE INDEX ix_tax_rate_category_fk ON tax_hu.tax_rate (tenant_id, category, id);

CREATE INDEX ix_tax_rate_tenant_id ON tax_hu.tax_rate (tenant_id);

CREATE UNIQUE INDEX ix_tax_rate_tenant_id_id ON tax_hu.tax_rate (tenant_id, id);

CREATE INDEX ix_tax_rate_tenant_id_modified ON tax_hu.tax_rate (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_tax_hu_rate_code_from ON tax_hu.tax_rate (tenant_id, code, valid_from);

CREATE INDEX ix_tax_settings_tenant_id ON tax_hu.tax_settings (tenant_id);

CREATE UNIQUE INDEX ix_tax_settings_tenant_id_id ON tax_hu.tax_settings (tenant_id, id);

CREATE INDEX ix_tax_settings_tenant_id_modified ON tax_hu.tax_settings (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_tax_settings_singleton_tenant ON tax_hu.tax_settings (tenant_id);

ALTER TABLE tax_hu.tax_rate ADD CONSTRAINT fk_tax_rate_category FOREIGN KEY(tenant_id, category) REFERENCES tax_hu.tax_category (tenant_id, id) ON DELETE RESTRICT;
