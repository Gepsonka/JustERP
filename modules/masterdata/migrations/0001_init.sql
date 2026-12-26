-- masterdata: init
--
-- Generated from modules/masterdata/metadata by `erp db revision masterdata`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS masterdata;

CREATE TABLE masterdata.country (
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
    alpha2 TEXT NOT NULL,
    alpha3 TEXT NOT NULL,
    country_name TEXT NOT NULL,
    numeric_code TEXT,
    calling_code TEXT,
    currency UUID,
    active BOOLEAN DEFAULT TRUE NOT NULL,
    CONSTRAINT country_pkey PRIMARY KEY (id),
    CONSTRAINT ck_country_alpha2_format CHECK (alpha2 ~ '^[A-Z]{2}$'),
    CONSTRAINT ck_country_alpha3_format CHECK (alpha3 ~ '^[A-Z]{3}$'),
    CONSTRAINT ck_country_numeric_format CHECK (numeric_code IS NULL OR numeric_code ~ '^[0-9]{3}$'),
    CONSTRAINT country_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT country_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT country_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE masterdata.currency (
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
    currency_name TEXT NOT NULL,
    symbol TEXT,
    decimal_places BIGINT DEFAULT 2 NOT NULL,
    rounding TEXT DEFAULT 'half_up' NOT NULL,
    active BOOLEAN DEFAULT TRUE NOT NULL,
    CONSTRAINT currency_pkey PRIMARY KEY (id),
    CONSTRAINT ck_currency_code_format CHECK (code ~ '^[A-Z]{3}$'),
    CONSTRAINT ck_currency_decimal_places CHECK (decimal_places BETWEEN 0 AND 6),
    CONSTRAINT ck_currency_rounding CHECK (rounding IN ('half_up', 'half_even', 'up', 'down')),
    CONSTRAINT currency_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT currency_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT currency_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE masterdata.currency_rate (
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
    from_currency UUID NOT NULL,
    to_currency UUID NOT NULL,
    rate_date DATE NOT NULL,
    rate NUMERIC NOT NULL,
    source TEXT,
    CONSTRAINT currency_rate_pkey PRIMARY KEY (id),
    CONSTRAINT ck_currency_rate_pair CHECK (from_currency <> to_currency),
    CONSTRAINT ck_currency_rate_positive CHECK (rate > 0),
    CONSTRAINT ck_currency_rate_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT currency_rate_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT currency_rate_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT currency_rate_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE masterdata.uom (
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
    uom_name TEXT NOT NULL,
    symbol TEXT NOT NULL,
    category TEXT NOT NULL,
    active BOOLEAN DEFAULT TRUE NOT NULL,
    CONSTRAINT uom_pkey PRIMARY KEY (id),
    CONSTRAINT ck_uom_category CHECK (category IN ('Count', 'Mass', 'Volume', 'Length', 'Time')),
    CONSTRAINT uom_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT uom_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT uom_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE masterdata.uom_conversion (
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
    from_uom UUID NOT NULL,
    to_uom UUID NOT NULL,
    factor NUMERIC NOT NULL,
    CONSTRAINT uom_conversion_pkey PRIMARY KEY (id),
    CONSTRAINT ck_uom_conversion_factor_finite CHECK (factor > '-Infinity' AND factor < 'Infinity'),
    CONSTRAINT ck_uom_conversion_pair CHECK (from_uom <> to_uom),
    CONSTRAINT ck_uom_conversion_positive CHECK (factor > 0),
    CONSTRAINT uom_conversion_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT uom_conversion_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT uom_conversion_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_country_currency_fk ON masterdata.country (tenant_id, currency, id);

CREATE INDEX ix_country_tenant_id ON masterdata.country (tenant_id);

CREATE UNIQUE INDEX ix_country_tenant_id_id ON masterdata.country (tenant_id, id);

CREATE INDEX ix_country_tenant_id_modified ON masterdata.country (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_country_tenant_id_alpha2 ON masterdata.country (tenant_id, alpha2) WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX uq_country_tenant_id_alpha3 ON masterdata.country (tenant_id, alpha3) WHERE deleted_at IS NULL;

CREATE INDEX ix_currency_tenant_id ON masterdata.currency (tenant_id);

CREATE UNIQUE INDEX ix_currency_tenant_id_id ON masterdata.currency (tenant_id, id);

CREATE INDEX ix_currency_tenant_id_modified ON masterdata.currency (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_currency_tenant_id_code ON masterdata.currency (tenant_id, code) WHERE deleted_at IS NULL;

CREATE INDEX ix_currency_rate_lookup ON masterdata.currency_rate (tenant_id, from_currency, to_currency, rate_date DESC);

CREATE INDEX ix_currency_rate_tenant_id ON masterdata.currency_rate (tenant_id);

CREATE UNIQUE INDEX ix_currency_rate_tenant_id_id ON masterdata.currency_rate (tenant_id, id);

CREATE INDEX ix_currency_rate_tenant_id_modified ON masterdata.currency_rate (tenant_id, modified_at DESC, id);

CREATE INDEX ix_currency_rate_to_currency_fk ON masterdata.currency_rate (tenant_id, to_currency, id);

CREATE UNIQUE INDEX uq_currency_rate_pair_day ON masterdata.currency_rate (tenant_id, from_currency, to_currency, rate_date) WHERE deleted_at IS NULL;

CREATE INDEX ix_uom_tenant_id ON masterdata.uom (tenant_id);

CREATE UNIQUE INDEX ix_uom_tenant_id_id ON masterdata.uom (tenant_id, id);

CREATE INDEX ix_uom_tenant_id_modified ON masterdata.uom (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_uom_tenant_id_symbol ON masterdata.uom (tenant_id, symbol) WHERE deleted_at IS NULL;

CREATE INDEX ix_uom_conversion_from_uom_fk ON masterdata.uom_conversion (tenant_id, from_uom, id);

CREATE INDEX ix_uom_conversion_tenant_id ON masterdata.uom_conversion (tenant_id);

CREATE UNIQUE INDEX ix_uom_conversion_tenant_id_id ON masterdata.uom_conversion (tenant_id, id);

CREATE INDEX ix_uom_conversion_tenant_id_modified ON masterdata.uom_conversion (tenant_id, modified_at DESC, id);

CREATE INDEX ix_uom_conversion_to_uom_fk ON masterdata.uom_conversion (tenant_id, to_uom, id);

CREATE UNIQUE INDEX uq_uom_conversion_pair ON masterdata.uom_conversion (tenant_id, from_uom, to_uom) WHERE deleted_at IS NULL;

ALTER TABLE masterdata.country ADD CONSTRAINT fk_country_currency FOREIGN KEY(tenant_id, currency) REFERENCES masterdata.currency (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE masterdata.currency_rate ADD CONSTRAINT fk_currency_rate_from_currency FOREIGN KEY(tenant_id, from_currency) REFERENCES masterdata.currency (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE masterdata.currency_rate ADD CONSTRAINT fk_currency_rate_to_currency FOREIGN KEY(tenant_id, to_currency) REFERENCES masterdata.currency (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE masterdata.uom_conversion ADD CONSTRAINT fk_uom_conversion_from_uom FOREIGN KEY(tenant_id, from_uom) REFERENCES masterdata.uom (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE masterdata.uom_conversion ADD CONSTRAINT fk_uom_conversion_to_uom FOREIGN KEY(tenant_id, to_uom) REFERENCES masterdata.uom (tenant_id, id) ON DELETE RESTRICT;
