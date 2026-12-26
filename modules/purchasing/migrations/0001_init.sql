-- purchasing: init
--
-- Generated from modules/purchasing/metadata by `erp db revision purchasing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS purchasing;

CREATE TABLE purchasing.purchase_order (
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
    supplier UUID NOT NULL,
    order_date DATE NOT NULL,
    required_by_date DATE,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    status TEXT DEFAULT 'Draft' NOT NULL,
    subtotal NUMERIC,
    tax_total NUMERIC,
    grand_total NUMERIC,
    approval_cents BIGINT,
    CONSTRAINT purchase_order_pkey PRIMARY KEY (id),
    CONSTRAINT ck_purchase_order_grand_total_finite CHECK (grand_total > '-Infinity' AND grand_total < 'Infinity'),
    CONSTRAINT ck_purchase_order_status CHECK (status IN ('Draft', 'To Receive', 'Completed', 'Cancelled')),
    CONSTRAINT ck_purchase_order_subtotal_finite CHECK (subtotal > '-Infinity' AND subtotal < 'Infinity'),
    CONSTRAINT ck_purchase_order_tax_total_finite CHECK (tax_total > '-Infinity' AND tax_total < 'Infinity'),
    CONSTRAINT purchase_order_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchase_order_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT purchase_order_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE purchasing.purchase_order_line (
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
    item UUID NOT NULL,
    qty NUMERIC NOT NULL,
    rate NUMERIC,
    tax_rate NUMERIC,
    amount NUMERIC,
    CONSTRAINT purchase_order_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_purchase_order_line_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_purchase_order_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_purchase_order_line_qty_positive CHECK (qty > 0),
    CONSTRAINT ck_purchase_order_line_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_purchase_order_line_tax_range CHECK (tax_rate >= 0 AND tax_rate <= 100),
    CONSTRAINT ck_purchase_order_line_tax_rate_finite CHECK (tax_rate > '-Infinity' AND tax_rate < 'Infinity'),
    CONSTRAINT purchase_order_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchase_order_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE purchasing.purchase_receipt (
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
    supplier UUID NOT NULL,
    purchase_order UUID NOT NULL,
    posting_date DATE NOT NULL,
    warehouse UUID NOT NULL,
    stock_entry UUID,
    CONSTRAINT purchase_receipt_pkey PRIMARY KEY (id),
    CONSTRAINT purchase_receipt_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchase_receipt_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT purchase_receipt_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE purchasing.purchase_receipt_line (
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
    item UUID NOT NULL,
    qty NUMERIC NOT NULL,
    purchase_order_line UUID NOT NULL,
    rate NUMERIC,
    CONSTRAINT purchase_receipt_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_purchase_receipt_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_purchase_receipt_line_qty_positive CHECK (qty > 0),
    CONSTRAINT ck_purchase_receipt_line_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT purchase_receipt_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT purchase_receipt_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE purchasing.supplier (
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
    supplier_name TEXT NOT NULL,
    tax_id TEXT,
    email TEXT,
    phone TEXT,
    payment_terms BIGINT,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    disabled BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT supplier_pkey PRIMARY KEY (id),
    CONSTRAINT supplier_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT supplier_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT supplier_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_purchase_order_supplier_fk ON purchasing.purchase_order (tenant_id, supplier, id);

CREATE INDEX ix_purchase_order_tenant_id ON purchasing.purchase_order (tenant_id);

CREATE UNIQUE INDEX ix_purchase_order_tenant_id_id ON purchasing.purchase_order (tenant_id, id);

CREATE INDEX ix_purchase_order_tenant_id_modified ON purchasing.purchase_order (tenant_id, modified_at DESC, id);

CREATE INDEX ix_purchase_order_line_item_fk ON purchasing.purchase_order_line (tenant_id, item, id);

CREATE INDEX ix_purchase_order_line_parent ON purchasing.purchase_order_line (parent_id, parent_field, idx);

CREATE INDEX ix_purchase_order_line_tenant_id ON purchasing.purchase_order_line (tenant_id);

CREATE UNIQUE INDEX ix_purchase_order_line_tenant_id_id ON purchasing.purchase_order_line (tenant_id, id);

CREATE INDEX ix_purchase_order_line_tenant_id_modified ON purchasing.purchase_order_line (tenant_id, modified_at DESC, id);

CREATE INDEX ix_purchase_receipt_purchase_order_fk ON purchasing.purchase_receipt (tenant_id, purchase_order, id);

CREATE INDEX ix_purchase_receipt_stock_entry_fk ON purchasing.purchase_receipt (tenant_id, stock_entry, id);

CREATE INDEX ix_purchase_receipt_supplier_fk ON purchasing.purchase_receipt (tenant_id, supplier, id);

CREATE INDEX ix_purchase_receipt_tenant_id ON purchasing.purchase_receipt (tenant_id);

CREATE UNIQUE INDEX ix_purchase_receipt_tenant_id_id ON purchasing.purchase_receipt (tenant_id, id);

CREATE INDEX ix_purchase_receipt_tenant_id_modified ON purchasing.purchase_receipt (tenant_id, modified_at DESC, id);

CREATE INDEX ix_purchase_receipt_warehouse_fk ON purchasing.purchase_receipt (tenant_id, warehouse, id);

CREATE INDEX ix_purchase_receipt_line_item_fk ON purchasing.purchase_receipt_line (tenant_id, item, id);

CREATE INDEX ix_purchase_receipt_line_order_line ON purchasing.purchase_receipt_line (tenant_id, purchase_order_line) WHERE deleted_at IS NULL;

CREATE INDEX ix_purchase_receipt_line_parent ON purchasing.purchase_receipt_line (parent_id, parent_field, idx);

CREATE INDEX ix_purchase_receipt_line_tenant_id ON purchasing.purchase_receipt_line (tenant_id);

CREATE UNIQUE INDEX ix_purchase_receipt_line_tenant_id_id ON purchasing.purchase_receipt_line (tenant_id, id);

CREATE INDEX ix_purchase_receipt_line_tenant_id_modified ON purchasing.purchase_receipt_line (tenant_id, modified_at DESC, id);

CREATE INDEX ix_supplier_tenant_id ON purchasing.supplier (tenant_id);

CREATE UNIQUE INDEX ix_supplier_tenant_id_id ON purchasing.supplier (tenant_id, id);

CREATE INDEX ix_supplier_tenant_id_modified ON purchasing.supplier (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_supplier_tenant_id_supplier_name ON purchasing.supplier (tenant_id, supplier_name) WHERE deleted_at IS NULL;

ALTER TABLE purchasing.purchase_order ADD CONSTRAINT fk_purchase_order_supplier FOREIGN KEY(tenant_id, supplier) REFERENCES purchasing.supplier (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE purchasing.purchase_order_line ADD CONSTRAINT fk_purchase_order_line_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE purchasing.purchase_order_line ADD CONSTRAINT fk_purchase_order_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES purchasing.purchase_order (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE purchasing.purchase_receipt ADD CONSTRAINT fk_purchase_receipt_purchase_order FOREIGN KEY(tenant_id, purchase_order) REFERENCES purchasing.purchase_order (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE purchasing.purchase_receipt ADD CONSTRAINT fk_purchase_receipt_stock_entry FOREIGN KEY(tenant_id, stock_entry) REFERENCES inventory.stock_entry (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE purchasing.purchase_receipt ADD CONSTRAINT fk_purchase_receipt_supplier FOREIGN KEY(tenant_id, supplier) REFERENCES purchasing.supplier (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE purchasing.purchase_receipt ADD CONSTRAINT fk_purchase_receipt_warehouse FOREIGN KEY(tenant_id, warehouse) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE purchasing.purchase_receipt_line ADD CONSTRAINT fk_purchase_receipt_line_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE purchasing.purchase_receipt_line ADD CONSTRAINT fk_purchase_receipt_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES purchasing.purchase_receipt (tenant_id, id) ON DELETE CASCADE;
