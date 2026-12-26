-- invoicing: init
--
-- Generated from modules/invoicing/metadata by `erp db revision invoicing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS invoicing;

CREATE TABLE invoicing.invoice_settings (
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
    base_currency TEXT DEFAULT '' NOT NULL,
    receivable_account UUID,
    income_account UUID,
    tax_payable_account UUID,
    payable_account UUID,
    expense_account UUID,
    tax_receivable_account UUID,
    CONSTRAINT invoice_settings_pkey PRIMARY KEY (id),
    CONSTRAINT invoice_settings_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT invoice_settings_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT invoice_settings_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE invoicing.purchase_invoice (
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
    supplier TEXT NOT NULL,
    supplier_id TEXT,
    posting_date DATE NOT NULL,
    due_date DATE,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    exchange_rate NUMERIC,
    base_currency TEXT DEFAULT 'USD' NOT NULL,
    party_country TEXT,
    tax_country TEXT,
    tax_number TEXT,
    tax_status TEXT,
    status TEXT DEFAULT 'Draft' NOT NULL,
    purchase_order TEXT,
    purchase_receipt TEXT,
    source_reference TEXT,
    tax_account UUID,
    subtotal NUMERIC DEFAULT 0 NOT NULL,
    tax_total NUMERIC DEFAULT 0 NOT NULL,
    grand_total NUMERIC DEFAULT 0 NOT NULL,
    outstanding_amount NUMERIC DEFAULT 0 NOT NULL,
    remarks TEXT,
    CONSTRAINT purchase_invoice_pkey PRIMARY KEY (id),
    CONSTRAINT ck_purchase_invoice_due_date CHECK (due_date IS NULL OR due_date >= posting_date),
    CONSTRAINT ck_purchase_invoice_exchange_rate_finite CHECK (exchange_rate > '-Infinity' AND exchange_rate < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_grand_total CHECK (grand_total >= 0 AND grand_total < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_grand_total_finite CHECK (grand_total > '-Infinity' AND grand_total < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_outstanding CHECK (outstanding_amount >= 0 AND outstanding_amount <= grand_total AND outstanding_amount < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_outstanding_amount_finite CHECK (outstanding_amount > '-Infinity' AND outstanding_amount < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_rate CHECK (exchange_rate IS NULL OR (exchange_rate > 0 AND exchange_rate < 10000000000000000)),
    CONSTRAINT ck_purchase_invoice_status CHECK (status IN ('Draft', 'Unpaid', 'Partially Paid', 'Paid', 'Cancelled')),
    CONSTRAINT ck_purchase_invoice_subtotal CHECK (subtotal >= 0 AND subtotal < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_subtotal_finite CHECK (subtotal > '-Infinity' AND subtotal < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_tax_status CHECK (tax_status IS NULL OR tax_status IN ('Business', 'Consumer', 'Exempt')),
    CONSTRAINT ck_purchase_invoice_tax_total CHECK (tax_total >= 0 AND tax_total < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_tax_total_finite CHECK (tax_total > '-Infinity' AND tax_total < 'Infinity'),
    CONSTRAINT purchase_invoice_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchase_invoice_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT purchase_invoice_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE invoicing.purchase_invoice_line (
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
    item TEXT NOT NULL,
    item_id TEXT,
    qty NUMERIC NOT NULL,
    rate NUMERIC DEFAULT 0 NOT NULL,
    amount NUMERIC DEFAULT 0 NOT NULL,
    expense_account UUID,
    tax_category TEXT,
    tax_rate NUMERIC,
    purchase_order_line TEXT,
    purchase_receipt_line TEXT,
    CONSTRAINT purchase_invoice_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_purchase_invoice_line_amount CHECK (amount >= 0 AND amount < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_line_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_line_qty CHECK (qty > 0 AND qty < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_line_rate CHECK (rate >= 0 AND rate < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_line_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_line_tax_rate CHECK (tax_rate >= 0 AND tax_rate <= 100),
    CONSTRAINT ck_purchase_invoice_line_tax_rate_finite CHECK (tax_rate > '-Infinity' AND tax_rate < 'Infinity'),
    CONSTRAINT purchase_invoice_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchase_invoice_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE invoicing.purchase_invoice_tax (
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
    tax_code TEXT NOT NULL,
    tax_category TEXT DEFAULT 'standard' NOT NULL,
    rate NUMERIC DEFAULT 0 NOT NULL,
    taxable_base NUMERIC DEFAULT 0 NOT NULL,
    tax_amount NUMERIC DEFAULT 0 NOT NULL,
    tax_account UUID,
    reverse_charge BOOLEAN DEFAULT FALSE NOT NULL,
    exemption_reason TEXT,
    CONSTRAINT purchase_invoice_tax_pkey PRIMARY KEY (id),
    CONSTRAINT ck_purchase_invoice_tax_amount CHECK (tax_amount >= 0 AND tax_amount < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_tax_base CHECK (taxable_base >= 0 AND taxable_base < 10000000000000000),
    CONSTRAINT ck_purchase_invoice_tax_rate CHECK (rate >= 0 AND rate <= 100),
    CONSTRAINT ck_purchase_invoice_tax_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_tax_tax_amount_finite CHECK (tax_amount > '-Infinity' AND tax_amount < 'Infinity'),
    CONSTRAINT ck_purchase_invoice_tax_taxable_base_finite CHECK (taxable_base > '-Infinity' AND taxable_base < 'Infinity'),
    CONSTRAINT purchase_invoice_tax_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchase_invoice_tax_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE invoicing.sales_invoice (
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
    customer TEXT NOT NULL,
    customer_id TEXT,
    posting_date DATE NOT NULL,
    due_date DATE,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    exchange_rate NUMERIC,
    base_currency TEXT DEFAULT 'USD' NOT NULL,
    party_country TEXT,
    tax_country TEXT,
    tax_number TEXT,
    tax_status TEXT,
    status TEXT DEFAULT 'Draft' NOT NULL,
    sales_order TEXT,
    delivery_note TEXT,
    source_reference TEXT,
    tax_account UUID,
    subtotal NUMERIC DEFAULT 0 NOT NULL,
    tax_total NUMERIC DEFAULT 0 NOT NULL,
    grand_total NUMERIC DEFAULT 0 NOT NULL,
    outstanding_amount NUMERIC DEFAULT 0 NOT NULL,
    remarks TEXT,
    CONSTRAINT sales_invoice_pkey PRIMARY KEY (id),
    CONSTRAINT ck_sales_invoice_due_date CHECK (due_date IS NULL OR due_date >= posting_date),
    CONSTRAINT ck_sales_invoice_exchange_rate_finite CHECK (exchange_rate > '-Infinity' AND exchange_rate < 'Infinity'),
    CONSTRAINT ck_sales_invoice_grand_total CHECK (grand_total >= 0 AND grand_total < 10000000000000000),
    CONSTRAINT ck_sales_invoice_grand_total_finite CHECK (grand_total > '-Infinity' AND grand_total < 'Infinity'),
    CONSTRAINT ck_sales_invoice_outstanding CHECK (outstanding_amount >= 0 AND outstanding_amount <= grand_total AND outstanding_amount < 10000000000000000),
    CONSTRAINT ck_sales_invoice_outstanding_amount_finite CHECK (outstanding_amount > '-Infinity' AND outstanding_amount < 'Infinity'),
    CONSTRAINT ck_sales_invoice_rate CHECK (exchange_rate IS NULL OR (exchange_rate > 0 AND exchange_rate < 10000000000000000)),
    CONSTRAINT ck_sales_invoice_status CHECK (status IN ('Draft', 'Unpaid', 'Partially Paid', 'Paid', 'Cancelled')),
    CONSTRAINT ck_sales_invoice_subtotal CHECK (subtotal >= 0 AND subtotal < 10000000000000000),
    CONSTRAINT ck_sales_invoice_subtotal_finite CHECK (subtotal > '-Infinity' AND subtotal < 'Infinity'),
    CONSTRAINT ck_sales_invoice_tax_status CHECK (tax_status IS NULL OR tax_status IN ('Business', 'Consumer', 'Exempt')),
    CONSTRAINT ck_sales_invoice_tax_total CHECK (tax_total >= 0 AND tax_total < 10000000000000000),
    CONSTRAINT ck_sales_invoice_tax_total_finite CHECK (tax_total > '-Infinity' AND tax_total < 'Infinity'),
    CONSTRAINT sales_invoice_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT sales_invoice_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT sales_invoice_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE invoicing.sales_invoice_line (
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
    item TEXT NOT NULL,
    item_id TEXT,
    qty NUMERIC NOT NULL,
    rate NUMERIC DEFAULT 0 NOT NULL,
    amount NUMERIC DEFAULT 0 NOT NULL,
    income_account UUID,
    tax_category TEXT,
    tax_rate NUMERIC,
    sales_order_line TEXT,
    delivery_note_line TEXT,
    CONSTRAINT sales_invoice_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_sales_invoice_line_amount CHECK (amount >= 0 AND amount < 10000000000000000),
    CONSTRAINT ck_sales_invoice_line_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_sales_invoice_line_qty CHECK (qty > 0 AND qty < 10000000000000000),
    CONSTRAINT ck_sales_invoice_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_sales_invoice_line_rate CHECK (rate >= 0 AND rate < 10000000000000000),
    CONSTRAINT ck_sales_invoice_line_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_sales_invoice_line_tax_rate CHECK (tax_rate >= 0 AND tax_rate <= 100),
    CONSTRAINT ck_sales_invoice_line_tax_rate_finite CHECK (tax_rate > '-Infinity' AND tax_rate < 'Infinity'),
    CONSTRAINT sales_invoice_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT sales_invoice_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE invoicing.sales_invoice_tax (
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
    tax_code TEXT NOT NULL,
    tax_category TEXT DEFAULT 'standard' NOT NULL,
    rate NUMERIC DEFAULT 0 NOT NULL,
    taxable_base NUMERIC DEFAULT 0 NOT NULL,
    tax_amount NUMERIC DEFAULT 0 NOT NULL,
    tax_account UUID,
    reverse_charge BOOLEAN DEFAULT FALSE NOT NULL,
    exemption_reason TEXT,
    CONSTRAINT sales_invoice_tax_pkey PRIMARY KEY (id),
    CONSTRAINT ck_sales_invoice_tax_amount CHECK (tax_amount >= 0 AND tax_amount < 10000000000000000),
    CONSTRAINT ck_sales_invoice_tax_base CHECK (taxable_base >= 0 AND taxable_base < 10000000000000000),
    CONSTRAINT ck_sales_invoice_tax_rate CHECK (rate >= 0 AND rate <= 100),
    CONSTRAINT ck_sales_invoice_tax_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_sales_invoice_tax_tax_amount_finite CHECK (tax_amount > '-Infinity' AND tax_amount < 'Infinity'),
    CONSTRAINT ck_sales_invoice_tax_taxable_base_finite CHECK (taxable_base > '-Infinity' AND taxable_base < 'Infinity'),
    CONSTRAINT sales_invoice_tax_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT sales_invoice_tax_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE INDEX ix_invoice_settings_tenant_id ON invoicing.invoice_settings (tenant_id);

CREATE UNIQUE INDEX ix_invoice_settings_tenant_id_id ON invoicing.invoice_settings (tenant_id, id);

CREATE INDEX ix_invoice_settings_tenant_id_modified ON invoicing.invoice_settings (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_invoice_settings_singleton_tenant ON invoicing.invoice_settings (tenant_id);

CREATE INDEX ix_purchase_invoice_outstanding ON invoicing.purchase_invoice (tenant_id, status, outstanding_amount) WHERE docstatus = 1 AND outstanding_amount > 0;

CREATE INDEX ix_purchase_invoice_posting_date ON invoicing.purchase_invoice (tenant_id, posting_date DESC);

CREATE INDEX ix_purchase_invoice_purchase_order ON invoicing.purchase_invoice (tenant_id, purchase_order) WHERE purchase_order IS NOT NULL;

CREATE INDEX ix_purchase_invoice_purchase_receipt ON invoicing.purchase_invoice (tenant_id, purchase_receipt) WHERE purchase_receipt IS NOT NULL;

CREATE INDEX ix_purchase_invoice_supplier ON invoicing.purchase_invoice (tenant_id, supplier);

CREATE INDEX ix_purchase_invoice_tax_account_fk ON invoicing.purchase_invoice (tenant_id, tax_account, id);

CREATE INDEX ix_purchase_invoice_tenant_id ON invoicing.purchase_invoice (tenant_id);

CREATE UNIQUE INDEX ix_purchase_invoice_tenant_id_id ON invoicing.purchase_invoice (tenant_id, id);

CREATE INDEX ix_purchase_invoice_tenant_id_modified ON invoicing.purchase_invoice (tenant_id, modified_at DESC, id);

CREATE INDEX ix_purchase_invoice_line_expense_account_fk ON invoicing.purchase_invoice_line (tenant_id, expense_account, id);

CREATE INDEX ix_purchase_invoice_line_item ON invoicing.purchase_invoice_line (tenant_id, item_id) WHERE item_id IS NOT NULL;

CREATE INDEX ix_purchase_invoice_line_order_line ON invoicing.purchase_invoice_line (tenant_id, purchase_order_line) WHERE purchase_order_line IS NOT NULL;

CREATE INDEX ix_purchase_invoice_line_parent ON invoicing.purchase_invoice_line (parent_id, parent_field, idx);

CREATE INDEX ix_purchase_invoice_line_receipt_line ON invoicing.purchase_invoice_line (tenant_id, purchase_receipt_line) WHERE purchase_receipt_line IS NOT NULL;

CREATE INDEX ix_purchase_invoice_line_tenant_id ON invoicing.purchase_invoice_line (tenant_id);

CREATE UNIQUE INDEX ix_purchase_invoice_line_tenant_id_id ON invoicing.purchase_invoice_line (tenant_id, id);

CREATE INDEX ix_purchase_invoice_line_tenant_id_modified ON invoicing.purchase_invoice_line (tenant_id, modified_at DESC, id);

CREATE INDEX ix_purchase_invoice_tax_code ON invoicing.purchase_invoice_tax (tenant_id, parent_id, tax_code);

CREATE INDEX ix_purchase_invoice_tax_parent ON invoicing.purchase_invoice_tax (parent_id, parent_field, idx);

CREATE INDEX ix_purchase_invoice_tax_tax_account_fk ON invoicing.purchase_invoice_tax (tenant_id, tax_account, id);

CREATE INDEX ix_purchase_invoice_tax_tenant_id ON invoicing.purchase_invoice_tax (tenant_id);

CREATE UNIQUE INDEX ix_purchase_invoice_tax_tenant_id_id ON invoicing.purchase_invoice_tax (tenant_id, id);

CREATE INDEX ix_purchase_invoice_tax_tenant_id_modified ON invoicing.purchase_invoice_tax (tenant_id, modified_at DESC, id);

CREATE INDEX ix_sales_invoice_customer ON invoicing.sales_invoice (tenant_id, customer);

CREATE INDEX ix_sales_invoice_delivery_note ON invoicing.sales_invoice (tenant_id, delivery_note) WHERE delivery_note IS NOT NULL;

CREATE INDEX ix_sales_invoice_outstanding ON invoicing.sales_invoice (tenant_id, status, outstanding_amount) WHERE docstatus = 1 AND outstanding_amount > 0;

CREATE INDEX ix_sales_invoice_posting_date ON invoicing.sales_invoice (tenant_id, posting_date DESC);

CREATE INDEX ix_sales_invoice_sales_order ON invoicing.sales_invoice (tenant_id, sales_order) WHERE sales_order IS NOT NULL;

CREATE INDEX ix_sales_invoice_tax_account_fk ON invoicing.sales_invoice (tenant_id, tax_account, id);

CREATE INDEX ix_sales_invoice_tenant_id ON invoicing.sales_invoice (tenant_id);

CREATE UNIQUE INDEX ix_sales_invoice_tenant_id_id ON invoicing.sales_invoice (tenant_id, id);

CREATE INDEX ix_sales_invoice_tenant_id_modified ON invoicing.sales_invoice (tenant_id, modified_at DESC, id);

CREATE INDEX ix_sales_invoice_line_delivery_line ON invoicing.sales_invoice_line (tenant_id, delivery_note_line) WHERE delivery_note_line IS NOT NULL;

CREATE INDEX ix_sales_invoice_line_income_account_fk ON invoicing.sales_invoice_line (tenant_id, income_account, id);

CREATE INDEX ix_sales_invoice_line_item ON invoicing.sales_invoice_line (tenant_id, item_id) WHERE item_id IS NOT NULL;

CREATE INDEX ix_sales_invoice_line_order_line ON invoicing.sales_invoice_line (tenant_id, sales_order_line) WHERE sales_order_line IS NOT NULL;

CREATE INDEX ix_sales_invoice_line_parent ON invoicing.sales_invoice_line (parent_id, parent_field, idx);

CREATE INDEX ix_sales_invoice_line_tenant_id ON invoicing.sales_invoice_line (tenant_id);

CREATE UNIQUE INDEX ix_sales_invoice_line_tenant_id_id ON invoicing.sales_invoice_line (tenant_id, id);

CREATE INDEX ix_sales_invoice_line_tenant_id_modified ON invoicing.sales_invoice_line (tenant_id, modified_at DESC, id);

CREATE INDEX ix_sales_invoice_tax_code ON invoicing.sales_invoice_tax (tenant_id, parent_id, tax_code);

CREATE INDEX ix_sales_invoice_tax_parent ON invoicing.sales_invoice_tax (parent_id, parent_field, idx);

CREATE INDEX ix_sales_invoice_tax_tax_account_fk ON invoicing.sales_invoice_tax (tenant_id, tax_account, id);

CREATE INDEX ix_sales_invoice_tax_tenant_id ON invoicing.sales_invoice_tax (tenant_id);

CREATE UNIQUE INDEX ix_sales_invoice_tax_tenant_id_id ON invoicing.sales_invoice_tax (tenant_id, id);

CREATE INDEX ix_sales_invoice_tax_tenant_id_modified ON invoicing.sales_invoice_tax (tenant_id, modified_at DESC, id);

ALTER TABLE invoicing.invoice_settings ADD CONSTRAINT fk_invoice_settings_expense_account FOREIGN KEY(tenant_id, expense_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.invoice_settings ADD CONSTRAINT fk_invoice_settings_income_account FOREIGN KEY(tenant_id, income_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.invoice_settings ADD CONSTRAINT fk_invoice_settings_payable_account FOREIGN KEY(tenant_id, payable_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.invoice_settings ADD CONSTRAINT fk_invoice_settings_receivable_account FOREIGN KEY(tenant_id, receivable_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.invoice_settings ADD CONSTRAINT fk_invoice_settings_tax_payable_account FOREIGN KEY(tenant_id, tax_payable_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.invoice_settings ADD CONSTRAINT fk_invoice_settings_tax_receivable_account FOREIGN KEY(tenant_id, tax_receivable_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT fk_purchase_invoice_tax_account FOREIGN KEY(tenant_id, tax_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.purchase_invoice_line ADD CONSTRAINT fk_purchase_invoice_line_expense_account FOREIGN KEY(tenant_id, expense_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.purchase_invoice_line ADD CONSTRAINT fk_purchase_invoice_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES invoicing.purchase_invoice (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE invoicing.purchase_invoice_tax ADD CONSTRAINT fk_purchase_invoice_tax_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES invoicing.purchase_invoice (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE invoicing.purchase_invoice_tax ADD CONSTRAINT fk_purchase_invoice_tax_tax_account FOREIGN KEY(tenant_id, tax_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT fk_sales_invoice_tax_account FOREIGN KEY(tenant_id, tax_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT fk_sales_invoice_line_income_account FOREIGN KEY(tenant_id, income_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT fk_sales_invoice_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES invoicing.sales_invoice (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE invoicing.sales_invoice_tax ADD CONSTRAINT fk_sales_invoice_tax_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES invoicing.sales_invoice (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE invoicing.sales_invoice_tax ADD CONSTRAINT fk_sales_invoice_tax_tax_account FOREIGN KEY(tenant_id, tax_account) REFERENCES accounting.account (tenant_id, id) ON DELETE RESTRICT;
