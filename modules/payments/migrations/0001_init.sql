-- payments: init
--
-- Generated from modules/payments/metadata by `erp db revision payments`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS payments;

CREATE TABLE payments.bank_account (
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
    bank_name TEXT NOT NULL,
    account_number TEXT,
    iban TEXT,
    account UUID NOT NULL,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    active BOOLEAN DEFAULT TRUE NOT NULL,
    CONSTRAINT bank_account_pkey PRIMARY KEY (id),
    CONSTRAINT bank_account_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT bank_account_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT bank_account_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE payments.bank_statement (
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
    bank_account UUID NOT NULL,
    statement_date DATE NOT NULL,
    period_start DATE,
    period_end DATE,
    opening_balance NUMERIC DEFAULT 0 NOT NULL,
    closing_balance NUMERIC DEFAULT 0 NOT NULL,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    source_file_name TEXT,
    source_hash TEXT,
    imported_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT bank_statement_pkey PRIMARY KEY (id),
    CONSTRAINT bank_statement_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT bank_statement_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT bank_statement_tenant_id_name_key UNIQUE (tenant_id, name),
    CONSTRAINT ck_bank_statement_closing CHECK (abs(closing_balance) < 10000000000000000),
    CONSTRAINT ck_bank_statement_closing_balance_finite CHECK (closing_balance > '-Infinity' AND closing_balance < 'Infinity'),
    CONSTRAINT ck_bank_statement_opening CHECK (abs(opening_balance) < 10000000000000000),
    CONSTRAINT ck_bank_statement_opening_balance_finite CHECK (opening_balance > '-Infinity' AND opening_balance < 'Infinity'),
    CONSTRAINT ck_bank_statement_period CHECK (period_start IS NULL OR period_end IS NULL OR period_end >= period_start)
);

CREATE TABLE payments.bank_statement_line (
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
    bank_account UUID NOT NULL,
    statement UUID NOT NULL,
    line_date DATE NOT NULL,
    description TEXT NOT NULL,
    amount NUMERIC NOT NULL,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    reference TEXT,
    status TEXT DEFAULT 'Unmatched' NOT NULL,
    payment_entry UUID,
    matched_amount NUMERIC DEFAULT 0 NOT NULL,
    fingerprint TEXT NOT NULL,
    CONSTRAINT bank_statement_line_pkey PRIMARY KEY (id),
    CONSTRAINT bank_statement_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT bank_statement_line_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT bank_statement_line_tenant_id_name_key UNIQUE (tenant_id, name),
    CONSTRAINT ck_bank_statement_line_amount CHECK (amount <> 0 AND abs(amount) < 10000000000000000),
    CONSTRAINT ck_bank_statement_line_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_bank_statement_line_matched CHECK (matched_amount >= 0 AND matched_amount <= abs(amount)),
    CONSTRAINT ck_bank_statement_line_matched_amount_finite CHECK (matched_amount > '-Infinity' AND matched_amount < 'Infinity'),
    CONSTRAINT ck_bank_statement_line_status CHECK (status IN ('Unmatched', 'Matched'))
);

CREATE TABLE payments.payment_allocation (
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
    invoice_type TEXT NOT NULL,
    invoice UUID NOT NULL,
    invoice_name TEXT,
    allocated_amount NUMERIC NOT NULL,
    invoice_base_amount NUMERIC DEFAULT 0 NOT NULL,
    CONSTRAINT payment_allocation_pkey PRIMARY KEY (id),
    CONSTRAINT ck_payment_allocation_allocated_amount_finite CHECK (allocated_amount > '-Infinity' AND allocated_amount < 'Infinity'),
    CONSTRAINT ck_payment_allocation_amount CHECK (allocated_amount > 0 AND allocated_amount < 10000000000000000),
    CONSTRAINT ck_payment_allocation_invoice_base CHECK (invoice_base_amount >= 0 AND invoice_base_amount < 10000000000000000),
    CONSTRAINT ck_payment_allocation_invoice_base_amount_finite CHECK (invoice_base_amount > '-Infinity' AND invoice_base_amount < 'Infinity'),
    CONSTRAINT ck_payment_allocation_invoice_type CHECK (invoice_type IN ('Sales Invoice', 'Purchase Invoice')),
    CONSTRAINT payment_allocation_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT payment_allocation_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE payments.payment_entry (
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
    payment_type TEXT DEFAULT 'Receive' NOT NULL,
    party TEXT NOT NULL,
    posting_date DATE NOT NULL,
    payment_account UUID NOT NULL,
    bank_account UUID,
    amount NUMERIC NOT NULL,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    exchange_rate NUMERIC,
    base_currency TEXT DEFAULT 'USD' NOT NULL,
    reference TEXT,
    status TEXT DEFAULT 'Draft' NOT NULL,
    unallocated_amount NUMERIC DEFAULT 0 NOT NULL,
    remarks TEXT,
    CONSTRAINT payment_entry_pkey PRIMARY KEY (id),
    CONSTRAINT ck_payment_entry_amount CHECK (amount > 0 AND amount < 10000000000000000),
    CONSTRAINT ck_payment_entry_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_payment_entry_exchange_rate_finite CHECK (exchange_rate > '-Infinity' AND exchange_rate < 'Infinity'),
    CONSTRAINT ck_payment_entry_payment_type CHECK (payment_type IN ('Receive', 'Pay')),
    CONSTRAINT ck_payment_entry_rate CHECK (exchange_rate IS NULL OR (exchange_rate > 0 AND exchange_rate < 10000000000000000)),
    CONSTRAINT ck_payment_entry_status CHECK (status IN ('Draft', 'Submitted', 'Cancelled')),
    CONSTRAINT ck_payment_entry_unallocated CHECK (unallocated_amount >= 0 AND unallocated_amount <= amount),
    CONSTRAINT ck_payment_entry_unallocated_amount_finite CHECK (unallocated_amount > '-Infinity' AND unallocated_amount < 'Infinity'),
    CONSTRAINT payment_entry_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT payment_entry_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT payment_entry_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE payments.payment_settings (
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
    advance_account UUID,
    exchange_gain_loss_account UUID,
    CONSTRAINT payment_settings_pkey PRIMARY KEY (id),
    CONSTRAINT payment_settings_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT payment_settings_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT payment_settings_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_bank_account_account_fk ON payments.bank_account (tenant_id, account, id);

CREATE INDEX ix_bank_account_tenant_id ON payments.bank_account (tenant_id);

CREATE UNIQUE INDEX ix_bank_account_tenant_id_id ON payments.bank_account (tenant_id, id);

CREATE INDEX ix_bank_account_tenant_id_modified ON payments.bank_account (tenant_id, modified_at DESC, id);

CREATE INDEX ix_bank_statement_date ON payments.bank_statement (tenant_id, bank_account, statement_date DESC);

CREATE INDEX ix_bank_statement_tenant_id ON payments.bank_statement (tenant_id);

CREATE UNIQUE INDEX ix_bank_statement_tenant_id_id ON payments.bank_statement (tenant_id, id);

CREATE INDEX ix_bank_statement_tenant_id_modified ON payments.bank_statement (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_bank_statement_source ON payments.bank_statement (tenant_id, bank_account, source_hash) WHERE source_hash IS NOT NULL AND deleted_at IS NULL;

CREATE INDEX ix_bank_statement_line_bank_account_fk ON payments.bank_statement_line (tenant_id, bank_account, id);

CREATE INDEX ix_bank_statement_line_payment_entry_fk ON payments.bank_statement_line (tenant_id, payment_entry, id);

CREATE INDEX ix_bank_statement_line_status ON payments.bank_statement_line (tenant_id, statement, status);

CREATE INDEX ix_bank_statement_line_tenant_id ON payments.bank_statement_line (tenant_id);

CREATE UNIQUE INDEX ix_bank_statement_line_tenant_id_id ON payments.bank_statement_line (tenant_id, id);

CREATE INDEX ix_bank_statement_line_tenant_id_modified ON payments.bank_statement_line (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_bank_statement_line_fingerprint ON payments.bank_statement_line (tenant_id, bank_account, fingerprint) WHERE deleted_at IS NULL;

CREATE INDEX ix_payment_allocation_invoice ON payments.payment_allocation (tenant_id, invoice);

CREATE INDEX ix_payment_allocation_parent ON payments.payment_allocation (parent_id, parent_field, idx);

CREATE INDEX ix_payment_allocation_tenant_id ON payments.payment_allocation (tenant_id);

CREATE UNIQUE INDEX ix_payment_allocation_tenant_id_id ON payments.payment_allocation (tenant_id, id);

CREATE INDEX ix_payment_allocation_tenant_id_modified ON payments.payment_allocation (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_payment_allocation_invoice ON payments.payment_allocation (tenant_id, parent_id, parent_field, invoice) WHERE deleted_at IS NULL;

CREATE INDEX ix_payment_entry_bank_account_fk ON payments.payment_entry (tenant_id, bank_account, id);

CREATE INDEX ix_payment_entry_party ON payments.payment_entry (tenant_id, party);

CREATE INDEX ix_payment_entry_payment_account_fk ON payments.payment_entry (tenant_id, payment_account, id);

CREATE INDEX ix_payment_entry_posting_date ON payments.payment_entry (tenant_id, posting_date DESC);

CREATE INDEX ix_payment_entry_tenant_id ON payments.payment_entry (tenant_id);

CREATE UNIQUE INDEX ix_payment_entry_tenant_id_id ON payments.payment_entry (tenant_id, id);

CREATE INDEX ix_payment_entry_tenant_id_modified ON payments.payment_entry (tenant_id, modified_at DESC, id);

CREATE INDEX ix_payment_settings_tenant_id ON payments.payment_settings (tenant_id);

CREATE UNIQUE INDEX ix_payment_settings_tenant_id_id ON payments.payment_settings (tenant_id, id);

CREATE INDEX ix_payment_settings_tenant_id_modified ON payments.payment_settings (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_payment_settings_singleton_tenant ON payments.payment_settings (tenant_id);

ALTER TABLE payments.bank_account ADD CONSTRAINT fk_bank_account_account FOREIGN KEY(tenant_id, account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.bank_statement ADD CONSTRAINT fk_bank_statement_bank_account FOREIGN KEY(tenant_id, bank_account) REFERENCES payments.bank_account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.bank_statement_line ADD CONSTRAINT fk_bank_statement_line_bank_account FOREIGN KEY(tenant_id, bank_account) REFERENCES payments.bank_account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.bank_statement_line ADD CONSTRAINT fk_bank_statement_line_payment_entry FOREIGN KEY(tenant_id, payment_entry) REFERENCES payments.payment_entry (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.bank_statement_line ADD CONSTRAINT fk_bank_statement_line_statement FOREIGN KEY(tenant_id, statement) REFERENCES payments.bank_statement (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.payment_allocation ADD CONSTRAINT fk_payment_allocation_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES payments.payment_entry (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE payments.payment_entry ADD CONSTRAINT fk_payment_entry_bank_account FOREIGN KEY(tenant_id, bank_account) REFERENCES payments.bank_account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.payment_entry ADD CONSTRAINT fk_payment_entry_payment_account FOREIGN KEY(tenant_id, payment_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.payment_settings ADD CONSTRAINT fk_payment_settings_advance_account FOREIGN KEY(tenant_id, advance_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE payments.payment_settings ADD CONSTRAINT fk_payment_settings_exchange_gain_loss_account FOREIGN KEY(tenant_id, exchange_gain_loss_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;
