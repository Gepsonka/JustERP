-- accounting: init
--
-- Generated from modules/accounting/metadata by `erp db revision accounting`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS accounting;

CREATE TABLE accounting.account (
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
    account_code TEXT NOT NULL,
    account_name TEXT NOT NULL,
    root_type TEXT NOT NULL,
    account_type TEXT DEFAULT 'none' NOT NULL,
    parent_account UUID,
    is_group BOOLEAN DEFAULT FALSE NOT NULL,
    currency TEXT,
    disabled BOOLEAN DEFAULT FALSE NOT NULL,
    is_system BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT account_pkey PRIMARY KEY (id),
    CONSTRAINT account_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT account_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT account_tenant_id_name_key UNIQUE (tenant_id, name),
    CONSTRAINT ck_account_account_type CHECK (account_type IN ('receivable', 'payable', 'bank', 'cash', 'stock', 'tax', 'depreciation', 'fixed_asset', 'none')),
    CONSTRAINT ck_account_root_type CHECK (root_type IN ('Asset', 'Liability', 'Equity', 'Income', 'Expense'))
);

CREATE TABLE accounting.fiscal_period (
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
    fiscal_year UUID NOT NULL,
    period_name TEXT NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    is_closed BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT fiscal_period_pkey PRIMARY KEY (id),
    CONSTRAINT ck_fiscal_period_range CHECK (end_date >= start_date),
    CONSTRAINT fiscal_period_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT fiscal_period_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT fiscal_period_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE accounting.fiscal_year (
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
    year_name TEXT NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    is_closed BOOLEAN DEFAULT FALSE NOT NULL,
    closed_by TEXT,
    closed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT fiscal_year_pkey PRIMARY KEY (id),
    CONSTRAINT ck_fiscal_year_range CHECK (end_date >= start_date),
    CONSTRAINT fiscal_year_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT fiscal_year_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT fiscal_year_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE accounting.gl_entry (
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
    account UUID NOT NULL,
    posting_date DATE NOT NULL,
    debit NUMERIC NOT NULL,
    credit NUMERIC NOT NULL,
    transaction_currency TEXT,
    transaction_amount NUMERIC,
    exchange_rate NUMERIC,
    party_type TEXT,
    party TEXT,
    fiscal_year UUID,
    remarks TEXT,
    source_entity TEXT,
    source_id UUID,
    reversal_of UUID,
    is_reversal BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT gl_entry_pkey PRIMARY KEY (id),
    CONSTRAINT ck_gl_entry_amounts_bounds CHECK (abs(debit) < 10000000000000000
AND abs(credit) < 10000000000000000
AND debit = round(debit, 4)
AND credit = round(credit, 4)
AND (transaction_amount IS NULL OR abs(transaction_amount) < 10000000000000000)
AND (exchange_rate IS NULL OR abs(exchange_rate) < 10000000000000000)),
    CONSTRAINT ck_gl_entry_credit_finite CHECK (credit > '-Infinity' AND credit < 'Infinity'),
    CONSTRAINT ck_gl_entry_debit_finite CHECK (debit > '-Infinity' AND debit < 'Infinity'),
    CONSTRAINT ck_gl_entry_exchange_rate_finite CHECK (exchange_rate > '-Infinity' AND exchange_rate < 'Infinity'),
    CONSTRAINT ck_gl_entry_rate_positive CHECK (exchange_rate IS NULL OR exchange_rate > 0),
    CONSTRAINT ck_gl_entry_reversal_link CHECK (NOT is_reversal OR reversal_of IS NOT NULL),
    CONSTRAINT ck_gl_entry_sides CHECK ((NOT is_reversal AND ((debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0)))
OR (is_reversal AND ((debit < 0 AND credit = 0) OR (credit < 0 AND debit = 0)))),
    CONSTRAINT ck_gl_entry_transaction_amount_finite CHECK (transaction_amount > '-Infinity' AND transaction_amount < 'Infinity'),
    CONSTRAINT ck_gl_entry_txn_amount_non_negative CHECK (transaction_amount IS NULL OR transaction_amount >= 0),
    CONSTRAINT gl_entry_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT gl_entry_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT gl_entry_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE accounting.gl_entry_balance (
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
    account UUID NOT NULL,
    debit NUMERIC DEFAULT 0 NOT NULL,
    credit NUMERIC DEFAULT 0 NOT NULL,
    CONSTRAINT gl_entry_balance_pkey PRIMARY KEY (id),
    CONSTRAINT ck_gl_entry_balance_credit_finite CHECK (credit > '-Infinity' AND credit < 'Infinity'),
    CONSTRAINT ck_gl_entry_balance_debit_finite CHECK (debit > '-Infinity' AND debit < 'Infinity'),
    CONSTRAINT gl_entry_balance_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT gl_entry_balance_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT gl_entry_balance_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE accounting.journal_entry (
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
    posting_date DATE NOT NULL,
    fiscal_year UUID,
    remarks TEXT,
    is_closing_entry BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT journal_entry_pkey PRIMARY KEY (id),
    CONSTRAINT journal_entry_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT journal_entry_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT journal_entry_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE accounting.journal_entry_line (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    name TEXT,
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
    parent_id UUID NOT NULL,
    parent_field TEXT NOT NULL,
    idx INTEGER DEFAULT 0 NOT NULL,
    account UUID NOT NULL,
    debit NUMERIC DEFAULT 0 NOT NULL,
    credit NUMERIC DEFAULT 0 NOT NULL,
    transaction_currency TEXT,
    transaction_amount NUMERIC,
    exchange_rate NUMERIC,
    party_type TEXT,
    party TEXT,
    remarks TEXT,
    CONSTRAINT journal_entry_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_journal_entry_line_amounts_bounds CHECK (abs(debit) < 10000000000000000
AND abs(credit) < 10000000000000000
AND debit = round(debit, 4)
AND credit = round(credit, 4)
AND (transaction_amount IS NULL OR abs(transaction_amount) < 10000000000000000)
AND (exchange_rate IS NULL OR abs(exchange_rate) < 10000000000000000)),
    CONSTRAINT ck_journal_entry_line_credit_finite CHECK (credit > '-Infinity' AND credit < 'Infinity'),
    CONSTRAINT ck_journal_entry_line_credit_non_negative CHECK (credit >= 0),
    CONSTRAINT ck_journal_entry_line_debit_finite CHECK (debit > '-Infinity' AND debit < 'Infinity'),
    CONSTRAINT ck_journal_entry_line_debit_non_negative CHECK (debit >= 0),
    CONSTRAINT ck_journal_entry_line_exchange_rate_finite CHECK (exchange_rate > '-Infinity' AND exchange_rate < 'Infinity'),
    CONSTRAINT ck_journal_entry_line_rate_positive CHECK (exchange_rate IS NULL OR exchange_rate > 0),
    CONSTRAINT ck_journal_entry_line_transaction_amount_finite CHECK (transaction_amount > '-Infinity' AND transaction_amount < 'Infinity'),
    CONSTRAINT ck_journal_entry_line_txn_amount_non_negative CHECK (transaction_amount IS NULL OR transaction_amount >= 0),
    CONSTRAINT journal_entry_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT journal_entry_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE INDEX ix_account_parent_account_fk ON accounting.account (tenant_id, parent_account, id);

CREATE INDEX ix_account_tenant_id ON accounting.account (tenant_id);

CREATE UNIQUE INDEX ix_account_tenant_id_id ON accounting.account (tenant_id, id);

CREATE INDEX ix_account_tenant_id_modified ON accounting.account (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_account_tenant_id_account_code ON accounting.account (tenant_id, account_code) WHERE deleted_at IS NULL;

CREATE INDEX ix_fiscal_period_dates ON accounting.fiscal_period (tenant_id, start_date, end_date);

CREATE INDEX ix_fiscal_period_fiscal_year_fk ON accounting.fiscal_period (tenant_id, fiscal_year, id);

CREATE INDEX ix_fiscal_period_tenant_id ON accounting.fiscal_period (tenant_id);

CREATE UNIQUE INDEX ix_fiscal_period_tenant_id_id ON accounting.fiscal_period (tenant_id, id);

CREATE INDEX ix_fiscal_period_tenant_id_modified ON accounting.fiscal_period (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_fiscal_period_year_name ON accounting.fiscal_period (tenant_id, fiscal_year, period_name) WHERE deleted_at IS NULL;

CREATE INDEX ix_fiscal_year_tenant_id ON accounting.fiscal_year (tenant_id);

CREATE UNIQUE INDEX ix_fiscal_year_tenant_id_id ON accounting.fiscal_year (tenant_id, id);

CREATE INDEX ix_fiscal_year_tenant_id_modified ON accounting.fiscal_year (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_fiscal_year_tenant_id_year_name ON accounting.fiscal_year (tenant_id, year_name) WHERE deleted_at IS NULL;

CREATE INDEX ix_gl_entry_account_fk ON accounting.gl_entry (tenant_id, account, id);

CREATE INDEX ix_gl_entry_fiscal_year_fk ON accounting.gl_entry (tenant_id, fiscal_year, id);

CREATE INDEX ix_gl_entry_posting_date ON accounting.gl_entry (tenant_id, posting_date);

CREATE INDEX ix_gl_entry_reversal_of_fk ON accounting.gl_entry (tenant_id, reversal_of, id);

CREATE INDEX ix_gl_entry_source ON accounting.gl_entry (tenant_id, source_entity, source_id);

CREATE INDEX ix_gl_entry_tenant_id ON accounting.gl_entry (tenant_id);

CREATE UNIQUE INDEX ix_gl_entry_tenant_id_id ON accounting.gl_entry (tenant_id, id);

CREATE INDEX ix_gl_entry_tenant_id_modified ON accounting.gl_entry (tenant_id, modified_at DESC, id);

CREATE INDEX ix_gl_entry_balance_tenant_id ON accounting.gl_entry_balance (tenant_id);

CREATE UNIQUE INDEX ix_gl_entry_balance_tenant_id_id ON accounting.gl_entry_balance (tenant_id, id);

CREATE INDEX ix_gl_entry_balance_tenant_id_modified ON accounting.gl_entry_balance (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_gl_entry_balance_dims ON accounting.gl_entry_balance (tenant_id, account);

CREATE INDEX ix_journal_entry_fiscal_year_fk ON accounting.journal_entry (tenant_id, fiscal_year, id);

CREATE INDEX ix_journal_entry_posting_date ON accounting.journal_entry (tenant_id, posting_date);

CREATE INDEX ix_journal_entry_tenant_id ON accounting.journal_entry (tenant_id);

CREATE UNIQUE INDEX ix_journal_entry_tenant_id_id ON accounting.journal_entry (tenant_id, id);

CREATE INDEX ix_journal_entry_tenant_id_modified ON accounting.journal_entry (tenant_id, modified_at DESC, id);

CREATE INDEX ix_journal_entry_line_account_fk ON accounting.journal_entry_line (tenant_id, account, id);

CREATE INDEX ix_journal_entry_line_parent ON accounting.journal_entry_line (parent_id, parent_field, idx);

CREATE INDEX ix_journal_entry_line_tenant_id ON accounting.journal_entry_line (tenant_id);

CREATE UNIQUE INDEX ix_journal_entry_line_tenant_id_id ON accounting.journal_entry_line (tenant_id, id);

CREATE INDEX ix_journal_entry_line_tenant_id_modified ON accounting.journal_entry_line (tenant_id, modified_at DESC, id);

ALTER TABLE accounting.account ADD CONSTRAINT fk_account_parent_account FOREIGN KEY(tenant_id, parent_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.fiscal_period ADD CONSTRAINT fk_fiscal_period_fiscal_year FOREIGN KEY(tenant_id, fiscal_year) REFERENCES accounting.fiscal_year (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.gl_entry ADD CONSTRAINT fk_gl_entry_account FOREIGN KEY(tenant_id, account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.gl_entry ADD CONSTRAINT fk_gl_entry_fiscal_year FOREIGN KEY(tenant_id, fiscal_year) REFERENCES accounting.fiscal_year (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.gl_entry ADD CONSTRAINT fk_gl_entry_reversal_of FOREIGN KEY(tenant_id, reversal_of) REFERENCES accounting.gl_entry (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.gl_entry_balance ADD CONSTRAINT fk_gl_entry_balance_account FOREIGN KEY(tenant_id, account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.journal_entry ADD CONSTRAINT fk_journal_entry_fiscal_year FOREIGN KEY(tenant_id, fiscal_year) REFERENCES accounting.fiscal_year (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.journal_entry_line ADD CONSTRAINT fk_journal_entry_line_account FOREIGN KEY(tenant_id, account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE accounting.journal_entry_line ADD CONSTRAINT fk_journal_entry_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES accounting.journal_entry (tenant_id, id) ON DELETE CASCADE;
