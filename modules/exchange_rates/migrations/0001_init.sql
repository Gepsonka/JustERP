-- exchange_rates: init
--
-- Generated from modules/exchange_rates/metadata by `erp db revision exchange_rates`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS exchange_rates;

CREATE TABLE exchange_rates.fetched_rate (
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
    provider TEXT NOT NULL,
    rate_type TEXT NOT NULL,
    method TEXT NOT NULL,
    published TEXT,
    fetched_at TIMESTAMP WITH TIME ZONE,
    replaced_by_person BOOLEAN DEFAULT FALSE NOT NULL,
    currency_rate UUID NOT NULL,
    written_version BIGINT NOT NULL,
    rate_fetch UUID,
    CONSTRAINT fetched_rate_pkey PRIMARY KEY (id),
    CONSTRAINT ck_fetched_rate_method CHECK (method IN ('Published', 'Inverted', 'Cross rate')),
    CONSTRAINT ck_fetched_rate_positive CHECK (rate > 0),
    CONSTRAINT ck_fetched_rate_provider CHECK (provider IN ('ECB', 'MNB')),
    CONSTRAINT ck_fetched_rate_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_fetched_rate_rate_type CHECK (rate_type IN ('Mid')),
    CONSTRAINT fetched_rate_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT fetched_rate_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT fetched_rate_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE exchange_rates.rate_fetch (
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
    company UUID NOT NULL,
    accept_changes BOOLEAN DEFAULT FALSE NOT NULL,
    started_by TEXT DEFAULT 'Person' NOT NULL,
    status TEXT DEFAULT 'Queued' NOT NULL,
    provider TEXT,
    rate_type TEXT,
    expected_date DATE,
    latest_date DATE,
    attempts BIGINT DEFAULT 0 NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    next_attempt_at TIMESTAMP WITH TIME ZONE,
    problem TEXT,
    details TEXT,
    rates_added BIGINT DEFAULT 0 NOT NULL,
    rates_corrected BIGINT DEFAULT 0 NOT NULL,
    rates_unchanged BIGINT DEFAULT 0 NOT NULL,
    rates_kept BIGINT DEFAULT 0 NOT NULL,
    affected_currencies TEXT,
    unquoted_currencies TEXT,
    CONSTRAINT rate_fetch_pkey PRIMARY KEY (id),
    CONSTRAINT ck_rate_fetch_problem CHECK (problem IS NULL OR problem IN ('Not published yet', 'Some rates missing', 'Implausible change', 'Bank unreachable', 'Bank refused', 'Unexpected answer', 'Currency not offered', 'No company currency', 'Conflicting settings', 'Rates being changed', 'Internal error')),
    CONSTRAINT ck_rate_fetch_provider CHECK (provider IS NULL OR provider IN ('ECB', 'MNB')),
    CONSTRAINT ck_rate_fetch_rate_type CHECK (rate_type IS NULL OR rate_type IN ('Mid')),
    CONSTRAINT ck_rate_fetch_started_by CHECK (started_by IN ('Person', 'Schedule')),
    CONSTRAINT ck_rate_fetch_status CHECK (status IN ('Queued', 'Succeeded', 'Incomplete', 'Not published', 'Failed')),
    CONSTRAINT rate_fetch_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT rate_fetch_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT rate_fetch_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE exchange_rates.rate_settings (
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
    company UUID NOT NULL,
    enabled BOOLEAN DEFAULT FALSE NOT NULL,
    provider TEXT DEFAULT 'ECB' NOT NULL,
    rate_type TEXT DEFAULT 'Mid' NOT NULL,
    base_currency UUID,
    status TEXT DEFAULT 'Off' NOT NULL,
    problem TEXT,
    affected_currencies TEXT,
    latest_rate_date DATE,
    expected_rate_date DATE,
    stored_currency TEXT,
    unquoted_currencies TEXT,
    checked_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT rate_settings_pkey PRIMARY KEY (id),
    CONSTRAINT ck_rate_settings_problem CHECK (problem IS NULL OR problem IN ('Not published yet', 'Some rates missing', 'Implausible change', 'Bank unreachable', 'Bank refused', 'Unexpected answer', 'Currency not offered', 'No company currency', 'Conflicting settings', 'Rates being changed', 'Internal error')),
    CONSTRAINT ck_rate_settings_provider CHECK (provider IN ('ECB', 'MNB')),
    CONSTRAINT ck_rate_settings_rate_type CHECK (rate_type IN ('Mid')),
    CONSTRAINT ck_rate_settings_status CHECK (status IN ('Off', 'Waiting', 'Up to date', 'Incomplete', 'Outdated', 'Failed')),
    CONSTRAINT rate_settings_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT rate_settings_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT rate_settings_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_fetched_rate_currency_rate_fk ON exchange_rates.fetched_rate (tenant_id, currency_rate, id);

CREATE INDEX ix_fetched_rate_from_currency_fk ON exchange_rates.fetched_rate (tenant_id, from_currency, id);

CREATE INDEX ix_fetched_rate_rate_fetch_fk ON exchange_rates.fetched_rate (tenant_id, rate_fetch, id);

CREATE INDEX ix_fetched_rate_tenant_id ON exchange_rates.fetched_rate (tenant_id);

CREATE UNIQUE INDEX ix_fetched_rate_tenant_id_id ON exchange_rates.fetched_rate (tenant_id, id);

CREATE INDEX ix_fetched_rate_tenant_id_modified ON exchange_rates.fetched_rate (tenant_id, modified_at DESC, id);

CREATE INDEX ix_fetched_rate_to_currency_fk ON exchange_rates.fetched_rate (tenant_id, to_currency, id);

CREATE UNIQUE INDEX uq_fetched_rate_pair_day ON exchange_rates.fetched_rate (tenant_id, from_currency, to_currency, rate_date) WHERE deleted_at IS NULL;

CREATE INDEX ix_rate_fetch_company_fk ON exchange_rates.rate_fetch (tenant_id, company, id);

CREATE INDEX ix_rate_fetch_tenant_id ON exchange_rates.rate_fetch (tenant_id);

CREATE UNIQUE INDEX ix_rate_fetch_tenant_id_id ON exchange_rates.rate_fetch (tenant_id, id);

CREATE INDEX ix_rate_fetch_tenant_id_modified ON exchange_rates.rate_fetch (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_rate_fetch_schedule_day ON exchange_rates.rate_fetch (tenant_id, company, expected_date) WHERE started_by = 'Schedule' AND deleted_at IS NULL;

CREATE INDEX ix_rate_settings_base_currency_fk ON exchange_rates.rate_settings (tenant_id, base_currency, id);

CREATE INDEX ix_rate_settings_company_fk ON exchange_rates.rate_settings (tenant_id, company, id);

CREATE INDEX ix_rate_settings_tenant_id ON exchange_rates.rate_settings (tenant_id);

CREATE UNIQUE INDEX ix_rate_settings_tenant_id_id ON exchange_rates.rate_settings (tenant_id, id);

CREATE INDEX ix_rate_settings_tenant_id_modified ON exchange_rates.rate_settings (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_rate_settings_tenant_id_company ON exchange_rates.rate_settings (tenant_id, company) WHERE deleted_at IS NULL;

ALTER TABLE exchange_rates.fetched_rate ADD CONSTRAINT fk_fetched_rate_currency_rate FOREIGN KEY(tenant_id, currency_rate) REFERENCES masterdata.currency_rate (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE exchange_rates.fetched_rate ADD CONSTRAINT fk_fetched_rate_from_currency FOREIGN KEY(tenant_id, from_currency) REFERENCES masterdata.currency (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE exchange_rates.fetched_rate ADD CONSTRAINT fk_fetched_rate_rate_fetch FOREIGN KEY(tenant_id, rate_fetch) REFERENCES exchange_rates.rate_fetch (tenant_id, id) ON DELETE SET NULL (rate_fetch);

ALTER TABLE exchange_rates.fetched_rate ADD CONSTRAINT fk_fetched_rate_to_currency FOREIGN KEY(tenant_id, to_currency) REFERENCES masterdata.currency (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE exchange_rates.rate_fetch ADD CONSTRAINT fk_rate_fetch_company FOREIGN KEY(tenant_id, company) REFERENCES core.company (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE exchange_rates.rate_settings ADD CONSTRAINT fk_rate_settings_base_currency FOREIGN KEY(tenant_id, base_currency) REFERENCES masterdata.currency (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE exchange_rates.rate_settings ADD CONSTRAINT fk_rate_settings_company FOREIGN KEY(tenant_id, company) REFERENCES core.company (tenant_id, id) ON DELETE CASCADE;
