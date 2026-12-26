-- sales: init
--
-- Generated from modules/sales/metadata by `erp db revision sales`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS sales;

CREATE TABLE sales.delivery_note (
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
    customer UUID NOT NULL,
    sales_order UUID NOT NULL,
    posting_date DATE NOT NULL,
    warehouse UUID NOT NULL,
    stock_entry UUID,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    subtotal NUMERIC,
    discount_total NUMERIC,
    tax_total NUMERIC,
    grand_total NUMERIC,
    notes TEXT,
    CONSTRAINT delivery_note_pkey PRIMARY KEY (id),
    CONSTRAINT ck_delivery_note_discount_total_finite CHECK (discount_total > '-Infinity' AND discount_total < 'Infinity'),
    CONSTRAINT ck_delivery_note_grand_total_finite CHECK (grand_total > '-Infinity' AND grand_total < 'Infinity'),
    CONSTRAINT ck_delivery_note_subtotal_finite CHECK (subtotal > '-Infinity' AND subtotal < 'Infinity'),
    CONSTRAINT ck_delivery_note_tax_total_finite CHECK (tax_total > '-Infinity' AND tax_total < 'Infinity'),
    CONSTRAINT delivery_note_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT delivery_note_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT delivery_note_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE sales.delivery_note_line (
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
    sales_order_line UUID,
    discount_percent NUMERIC DEFAULT 0 NOT NULL,
    tax_rate NUMERIC DEFAULT 0 NOT NULL,
    amount NUMERIC,
    CONSTRAINT delivery_note_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_delivery_note_line_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_delivery_note_line_discount_percent_finite CHECK (discount_percent > '-Infinity' AND discount_percent < 'Infinity'),
    CONSTRAINT ck_delivery_note_line_discount_range CHECK (discount_percent >= 0 AND discount_percent <= 100),
    CONSTRAINT ck_delivery_note_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_delivery_note_line_qty_positive CHECK (qty > 0),
    CONSTRAINT ck_delivery_note_line_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_delivery_note_line_tax_range CHECK (tax_rate >= 0 AND tax_rate <= 100),
    CONSTRAINT ck_delivery_note_line_tax_rate_finite CHECK (tax_rate > '-Infinity' AND tax_rate < 'Infinity'),
    CONSTRAINT delivery_note_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT delivery_note_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE sales.item_price (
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
    item UUID NOT NULL,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    price NUMERIC NOT NULL,
    valid_from DATE,
    valid_until DATE,
    CONSTRAINT item_price_pkey PRIMARY KEY (id),
    CONSTRAINT ck_item_price_positive CHECK (price > 0),
    CONSTRAINT ck_item_price_price_finite CHECK (price > '-Infinity' AND price < 'Infinity'),
    CONSTRAINT ck_item_price_range CHECK (valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from),
    CONSTRAINT item_price_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT item_price_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT item_price_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE sales.quotation (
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
    customer UUID NOT NULL,
    valid_until DATE NOT NULL,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    status TEXT DEFAULT 'Draft' NOT NULL,
    subtotal NUMERIC,
    discount_total NUMERIC,
    tax_total NUMERIC,
    grand_total NUMERIC,
    notes TEXT,
    CONSTRAINT quotation_pkey PRIMARY KEY (id),
    CONSTRAINT ck_quotation_discount_total_finite CHECK (discount_total > '-Infinity' AND discount_total < 'Infinity'),
    CONSTRAINT ck_quotation_grand_total_finite CHECK (grand_total > '-Infinity' AND grand_total < 'Infinity'),
    CONSTRAINT ck_quotation_status CHECK (status IN ('Draft', 'Sent', 'Accepted', 'Expired', 'Lost')),
    CONSTRAINT ck_quotation_subtotal_finite CHECK (subtotal > '-Infinity' AND subtotal < 'Infinity'),
    CONSTRAINT ck_quotation_tax_total_finite CHECK (tax_total > '-Infinity' AND tax_total < 'Infinity'),
    CONSTRAINT quotation_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT quotation_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT quotation_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE sales.quotation_line (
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
    discount_percent NUMERIC DEFAULT 0 NOT NULL,
    tax_rate NUMERIC DEFAULT 0 NOT NULL,
    amount NUMERIC,
    CONSTRAINT quotation_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_quotation_line_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_quotation_line_discount_percent_finite CHECK (discount_percent > '-Infinity' AND discount_percent < 'Infinity'),
    CONSTRAINT ck_quotation_line_discount_range CHECK (discount_percent >= 0 AND discount_percent <= 100),
    CONSTRAINT ck_quotation_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_quotation_line_qty_positive CHECK (qty > 0),
    CONSTRAINT ck_quotation_line_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_quotation_line_tax_range CHECK (tax_rate >= 0 AND tax_rate <= 100),
    CONSTRAINT ck_quotation_line_tax_rate_finite CHECK (tax_rate > '-Infinity' AND tax_rate < 'Infinity'),
    CONSTRAINT quotation_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT quotation_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE sales.sales_order (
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
    customer UUID NOT NULL,
    source_quotation UUID,
    order_date DATE NOT NULL,
    delivery_date DATE,
    currency_code TEXT DEFAULT 'USD' NOT NULL,
    status TEXT DEFAULT 'Draft' NOT NULL,
    subtotal NUMERIC,
    discount_total NUMERIC,
    tax_total NUMERIC,
    grand_total NUMERIC,
    notes TEXT,
    CONSTRAINT sales_order_pkey PRIMARY KEY (id),
    CONSTRAINT ck_sales_order_discount_total_finite CHECK (discount_total > '-Infinity' AND discount_total < 'Infinity'),
    CONSTRAINT ck_sales_order_grand_total_finite CHECK (grand_total > '-Infinity' AND grand_total < 'Infinity'),
    CONSTRAINT ck_sales_order_status CHECK (status IN ('Draft', 'To Deliver', 'Completed', 'Cancelled')),
    CONSTRAINT ck_sales_order_subtotal_finite CHECK (subtotal > '-Infinity' AND subtotal < 'Infinity'),
    CONSTRAINT ck_sales_order_tax_total_finite CHECK (tax_total > '-Infinity' AND tax_total < 'Infinity'),
    CONSTRAINT sales_order_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT sales_order_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT sales_order_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE sales.sales_order_line (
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
    discount_percent NUMERIC DEFAULT 0 NOT NULL,
    tax_rate NUMERIC DEFAULT 0 NOT NULL,
    amount NUMERIC,
    CONSTRAINT sales_order_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_sales_order_line_amount_finite CHECK (amount > '-Infinity' AND amount < 'Infinity'),
    CONSTRAINT ck_sales_order_line_discount_percent_finite CHECK (discount_percent > '-Infinity' AND discount_percent < 'Infinity'),
    CONSTRAINT ck_sales_order_line_discount_range CHECK (discount_percent >= 0 AND discount_percent <= 100),
    CONSTRAINT ck_sales_order_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_sales_order_line_qty_positive CHECK (qty > 0),
    CONSTRAINT ck_sales_order_line_rate_finite CHECK (rate > '-Infinity' AND rate < 'Infinity'),
    CONSTRAINT ck_sales_order_line_tax_range CHECK (tax_rate >= 0 AND tax_rate <= 100),
    CONSTRAINT ck_sales_order_line_tax_rate_finite CHECK (tax_rate > '-Infinity' AND tax_rate < 'Infinity'),
    CONSTRAINT sales_order_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT sales_order_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE INDEX ix_delivery_note_customer_fk ON sales.delivery_note (tenant_id, customer, id);

CREATE INDEX ix_delivery_note_sales_order_fk ON sales.delivery_note (tenant_id, sales_order, id);

CREATE INDEX ix_delivery_note_stock_entry_fk ON sales.delivery_note (tenant_id, stock_entry, id);

CREATE INDEX ix_delivery_note_tenant_id ON sales.delivery_note (tenant_id);

CREATE UNIQUE INDEX ix_delivery_note_tenant_id_id ON sales.delivery_note (tenant_id, id);

CREATE INDEX ix_delivery_note_tenant_id_modified ON sales.delivery_note (tenant_id, modified_at DESC, id);

CREATE INDEX ix_delivery_note_warehouse_fk ON sales.delivery_note (tenant_id, warehouse, id);

CREATE INDEX ix_delivery_note_line_item_fk ON sales.delivery_note_line (tenant_id, item, id);

CREATE INDEX ix_delivery_note_line_order_line ON sales.delivery_note_line (tenant_id, sales_order_line) WHERE sales_order_line IS NOT NULL AND deleted_at IS NULL;

CREATE INDEX ix_delivery_note_line_parent ON sales.delivery_note_line (parent_id, parent_field, idx);

CREATE INDEX ix_delivery_note_line_tenant_id ON sales.delivery_note_line (tenant_id);

CREATE UNIQUE INDEX ix_delivery_note_line_tenant_id_id ON sales.delivery_note_line (tenant_id, id);

CREATE INDEX ix_delivery_note_line_tenant_id_modified ON sales.delivery_note_line (tenant_id, modified_at DESC, id);

CREATE INDEX ix_item_price_lookup ON sales.item_price (tenant_id, item, currency_code, valid_from);

CREATE INDEX ix_item_price_tenant_id ON sales.item_price (tenant_id);

CREATE UNIQUE INDEX ix_item_price_tenant_id_id ON sales.item_price (tenant_id, id);

CREATE INDEX ix_item_price_tenant_id_modified ON sales.item_price (tenant_id, modified_at DESC, id);

CREATE INDEX ix_quotation_customer_fk ON sales.quotation (tenant_id, customer, id);

CREATE INDEX ix_quotation_tenant_id ON sales.quotation (tenant_id);

CREATE UNIQUE INDEX ix_quotation_tenant_id_id ON sales.quotation (tenant_id, id);

CREATE INDEX ix_quotation_tenant_id_modified ON sales.quotation (tenant_id, modified_at DESC, id);

CREATE INDEX ix_quotation_line_item_fk ON sales.quotation_line (tenant_id, item, id);

CREATE INDEX ix_quotation_line_parent ON sales.quotation_line (parent_id, parent_field, idx);

CREATE INDEX ix_quotation_line_tenant_id ON sales.quotation_line (tenant_id);

CREATE UNIQUE INDEX ix_quotation_line_tenant_id_id ON sales.quotation_line (tenant_id, id);

CREATE INDEX ix_quotation_line_tenant_id_modified ON sales.quotation_line (tenant_id, modified_at DESC, id);

CREATE INDEX ix_sales_order_customer_fk ON sales.sales_order (tenant_id, customer, id);

CREATE INDEX ix_sales_order_source_quotation_fk ON sales.sales_order (tenant_id, source_quotation, id);

CREATE INDEX ix_sales_order_tenant_id ON sales.sales_order (tenant_id);

CREATE UNIQUE INDEX ix_sales_order_tenant_id_id ON sales.sales_order (tenant_id, id);

CREATE INDEX ix_sales_order_tenant_id_modified ON sales.sales_order (tenant_id, modified_at DESC, id);

CREATE INDEX ix_sales_order_line_item_fk ON sales.sales_order_line (tenant_id, item, id);

CREATE INDEX ix_sales_order_line_parent ON sales.sales_order_line (parent_id, parent_field, idx);

CREATE INDEX ix_sales_order_line_tenant_id ON sales.sales_order_line (tenant_id);

CREATE UNIQUE INDEX ix_sales_order_line_tenant_id_id ON sales.sales_order_line (tenant_id, id);

CREATE INDEX ix_sales_order_line_tenant_id_modified ON sales.sales_order_line (tenant_id, modified_at DESC, id);

ALTER TABLE sales.delivery_note ADD CONSTRAINT fk_delivery_note_customer FOREIGN KEY(tenant_id, customer) REFERENCES crm.customer (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.delivery_note ADD CONSTRAINT fk_delivery_note_sales_order FOREIGN KEY(tenant_id, sales_order) REFERENCES sales.sales_order (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.delivery_note ADD CONSTRAINT fk_delivery_note_stock_entry FOREIGN KEY(tenant_id, stock_entry) REFERENCES inventory.stock_entry (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.delivery_note ADD CONSTRAINT fk_delivery_note_warehouse FOREIGN KEY(tenant_id, warehouse) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.delivery_note_line ADD CONSTRAINT fk_delivery_note_line_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.delivery_note_line ADD CONSTRAINT fk_delivery_note_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES sales.delivery_note (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE sales.item_price ADD CONSTRAINT fk_item_price_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.quotation ADD CONSTRAINT fk_quotation_customer FOREIGN KEY(tenant_id, customer) REFERENCES crm.customer (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.quotation_line ADD CONSTRAINT fk_quotation_line_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.quotation_line ADD CONSTRAINT fk_quotation_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES sales.quotation (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE sales.sales_order ADD CONSTRAINT fk_sales_order_customer FOREIGN KEY(tenant_id, customer) REFERENCES crm.customer (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.sales_order ADD CONSTRAINT fk_sales_order_source_quotation FOREIGN KEY(tenant_id, source_quotation) REFERENCES sales.quotation (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.sales_order_line ADD CONSTRAINT fk_sales_order_line_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE sales.sales_order_line ADD CONSTRAINT fk_sales_order_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES sales.sales_order (tenant_id, id) ON DELETE CASCADE;
