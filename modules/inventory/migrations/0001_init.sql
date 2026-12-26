-- inventory: init
--
-- Generated from modules/inventory/metadata by `erp db revision inventory`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS inventory;

CREATE TABLE inventory.item (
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
    item_code TEXT NOT NULL,
    item_name TEXT NOT NULL,
    description TEXT,
    uom TEXT,
    is_stock_item BOOLEAN DEFAULT TRUE NOT NULL,
    reorder_level NUMERIC,
    reorder_qty NUMERIC,
    disabled BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT item_pkey PRIMARY KEY (id),
    CONSTRAINT ck_item_reorder_level_finite CHECK (reorder_level > '-Infinity' AND reorder_level < 'Infinity'),
    CONSTRAINT ck_item_reorder_qty_finite CHECK (reorder_qty > '-Infinity' AND reorder_qty < 'Infinity'),
    CONSTRAINT item_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT item_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT item_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE inventory.reorder_state (
    tenant_id UUID NOT NULL,
    item_id UUID NOT NULL,
    warehouse_id UUID NOT NULL,
    bin_qty NUMERIC NOT NULL,
    reorder_level NUMERIC NOT NULL,
    detected_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT reorder_state_pkey PRIMARY KEY (tenant_id, item_id, warehouse_id),
    CONSTRAINT ck_reorder_state_bin_qty_finite CHECK (bin_qty > '-Infinity' AND bin_qty < 'Infinity'),
    CONSTRAINT ck_reorder_state_reorder_level_finite CHECK (reorder_level > '-Infinity' AND reorder_level < 'Infinity')
);

CREATE TABLE inventory.stock_entry (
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
    entry_type TEXT NOT NULL,
    posting_date DATE NOT NULL,
    remarks TEXT,
    CONSTRAINT stock_entry_pkey PRIMARY KEY (id),
    CONSTRAINT ck_stock_entry_entry_type CHECK (entry_type IN ('Receipt', 'Issue', 'Transfer')),
    CONSTRAINT stock_entry_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT stock_entry_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT stock_entry_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE inventory.stock_entry_line (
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
    source_warehouse UUID,
    target_warehouse UUID,
    CONSTRAINT stock_entry_line_pkey PRIMARY KEY (id),
    CONSTRAINT ck_stock_entry_line_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT ck_stock_entry_line_qty_positive CHECK (qty > 0),
    CONSTRAINT stock_entry_line_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT stock_entry_line_docstatus_check CHECK (docstatus IN (0, 1, 2))
);

CREATE TABLE inventory.stock_ledger_entry (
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
    warehouse UUID NOT NULL,
    item UUID NOT NULL,
    qty NUMERIC NOT NULL,
    source_entity TEXT,
    source_id UUID,
    reversal_of UUID,
    is_reversal BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT stock_ledger_entry_pkey PRIMARY KEY (id),
    CONSTRAINT ck_stock_ledger_entry_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT stock_ledger_entry_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT stock_ledger_entry_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT stock_ledger_entry_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE inventory.stock_ledger_entry_balance (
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
    warehouse UUID NOT NULL,
    item UUID NOT NULL,
    qty NUMERIC DEFAULT 0 NOT NULL,
    CONSTRAINT stock_ledger_entry_balance_pkey PRIMARY KEY (id),
    CONSTRAINT ck_stock_ledger_entry_balance_qty_finite CHECK (qty > '-Infinity' AND qty < 'Infinity'),
    CONSTRAINT stock_ledger_entry_balance_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT stock_ledger_entry_balance_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT stock_ledger_entry_balance_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE inventory.warehouse (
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
    warehouse_name TEXT NOT NULL,
    parent_warehouse UUID,
    company UUID,
    disabled BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT warehouse_pkey PRIMARY KEY (id),
    CONSTRAINT warehouse_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT warehouse_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT warehouse_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_item_tenant_id ON inventory.item (tenant_id);

CREATE UNIQUE INDEX ix_item_tenant_id_id ON inventory.item (tenant_id, id);

CREATE INDEX ix_item_tenant_id_modified ON inventory.item (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_item_tenant_id_item_code ON inventory.item (tenant_id, item_code) WHERE deleted_at IS NULL;

CREATE INDEX ix_reorder_state_warehouse_id_fk ON inventory.reorder_state (tenant_id, warehouse_id);

CREATE INDEX ix_stock_entry_tenant_id ON inventory.stock_entry (tenant_id);

CREATE UNIQUE INDEX ix_stock_entry_tenant_id_id ON inventory.stock_entry (tenant_id, id);

CREATE INDEX ix_stock_entry_tenant_id_modified ON inventory.stock_entry (tenant_id, modified_at DESC, id);

CREATE INDEX ix_stock_entry_line_item_fk ON inventory.stock_entry_line (tenant_id, item, id);

CREATE INDEX ix_stock_entry_line_parent ON inventory.stock_entry_line (parent_id, parent_field, idx);

CREATE INDEX ix_stock_entry_line_source_warehouse_fk ON inventory.stock_entry_line (tenant_id, source_warehouse, id);

CREATE INDEX ix_stock_entry_line_target_warehouse_fk ON inventory.stock_entry_line (tenant_id, target_warehouse, id);

CREATE INDEX ix_stock_entry_line_tenant_id ON inventory.stock_entry_line (tenant_id);

CREATE UNIQUE INDEX ix_stock_entry_line_tenant_id_id ON inventory.stock_entry_line (tenant_id, id);

CREATE INDEX ix_stock_entry_line_tenant_id_modified ON inventory.stock_entry_line (tenant_id, modified_at DESC, id);

CREATE INDEX ix_stock_ledger_entry_dims ON inventory.stock_ledger_entry (tenant_id, warehouse, item);

CREATE INDEX ix_stock_ledger_entry_item_fk ON inventory.stock_ledger_entry (tenant_id, item, id);

CREATE INDEX ix_stock_ledger_entry_reversal_of_fk ON inventory.stock_ledger_entry (tenant_id, reversal_of, id);

CREATE INDEX ix_stock_ledger_entry_source ON inventory.stock_ledger_entry (tenant_id, source_entity, source_id);

CREATE INDEX ix_stock_ledger_entry_tenant_id ON inventory.stock_ledger_entry (tenant_id);

CREATE UNIQUE INDEX ix_stock_ledger_entry_tenant_id_id ON inventory.stock_ledger_entry (tenant_id, id);

CREATE INDEX ix_stock_ledger_entry_tenant_id_modified ON inventory.stock_ledger_entry (tenant_id, modified_at DESC, id);

CREATE INDEX ix_stock_ledger_entry_balance_item_fk ON inventory.stock_ledger_entry_balance (tenant_id, item, id);

CREATE INDEX ix_stock_ledger_entry_balance_tenant_id ON inventory.stock_ledger_entry_balance (tenant_id);

CREATE UNIQUE INDEX ix_stock_ledger_entry_balance_tenant_id_id ON inventory.stock_ledger_entry_balance (tenant_id, id);

CREATE INDEX ix_stock_ledger_entry_balance_tenant_id_modified ON inventory.stock_ledger_entry_balance (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_stock_ledger_entry_balance_dims ON inventory.stock_ledger_entry_balance (tenant_id, warehouse, item);

CREATE INDEX ix_warehouse_company_fk ON inventory.warehouse (tenant_id, company, id);

CREATE INDEX ix_warehouse_parent_warehouse_fk ON inventory.warehouse (tenant_id, parent_warehouse, id);

CREATE INDEX ix_warehouse_tenant_id ON inventory.warehouse (tenant_id);

CREATE UNIQUE INDEX ix_warehouse_tenant_id_id ON inventory.warehouse (tenant_id, id);

CREATE INDEX ix_warehouse_tenant_id_modified ON inventory.warehouse (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_warehouse_tenant_id_warehouse_name ON inventory.warehouse (tenant_id, warehouse_name) WHERE deleted_at IS NULL;

ALTER TABLE inventory.reorder_state ADD CONSTRAINT fk_reorder_state_item_id FOREIGN KEY(tenant_id, item_id) REFERENCES inventory.item (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE inventory.reorder_state ADD CONSTRAINT fk_reorder_state_warehouse_id FOREIGN KEY(tenant_id, warehouse_id) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE inventory.stock_entry_line ADD CONSTRAINT fk_stock_entry_line_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.stock_entry_line ADD CONSTRAINT fk_stock_entry_line_parent_id FOREIGN KEY(tenant_id, parent_id) REFERENCES inventory.stock_entry (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE inventory.stock_entry_line ADD CONSTRAINT fk_stock_entry_line_source_warehouse FOREIGN KEY(tenant_id, source_warehouse) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.stock_entry_line ADD CONSTRAINT fk_stock_entry_line_target_warehouse FOREIGN KEY(tenant_id, target_warehouse) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.stock_ledger_entry ADD CONSTRAINT fk_stock_ledger_entry_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.stock_ledger_entry ADD CONSTRAINT fk_stock_ledger_entry_reversal_of FOREIGN KEY(tenant_id, reversal_of) REFERENCES inventory.stock_ledger_entry (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.stock_ledger_entry ADD CONSTRAINT fk_stock_ledger_entry_warehouse FOREIGN KEY(tenant_id, warehouse) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.stock_ledger_entry_balance ADD CONSTRAINT fk_stock_ledger_entry_balance_item FOREIGN KEY(tenant_id, item) REFERENCES inventory.item (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.stock_ledger_entry_balance ADD CONSTRAINT fk_stock_ledger_entry_balance_warehouse FOREIGN KEY(tenant_id, warehouse) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.warehouse ADD CONSTRAINT fk_warehouse_company FOREIGN KEY(tenant_id, company) REFERENCES core.company (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE inventory.warehouse ADD CONSTRAINT fk_warehouse_parent_warehouse FOREIGN KEY(tenant_id, parent_warehouse) REFERENCES inventory.warehouse (tenant_id, id) ON DELETE RESTRICT;
