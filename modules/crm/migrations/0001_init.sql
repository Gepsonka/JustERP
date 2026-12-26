-- crm: init
--
-- Generated from modules/crm/metadata by `erp db revision crm`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS crm;

CREATE TABLE crm.address (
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
    customer UUID,
    contact UUID,
    kind TEXT DEFAULT 'Billing' NOT NULL,
    address_line1 TEXT NOT NULL,
    address_line2 TEXT,
    city TEXT,
    postal_code TEXT,
    country_code TEXT,
    CONSTRAINT address_pkey PRIMARY KEY (id),
    CONSTRAINT address_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT address_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT address_tenant_id_name_key UNIQUE (tenant_id, name),
    CONSTRAINT ck_address_kind CHECK (kind IN ('Billing', 'Shipping', 'Other')),
    CONSTRAINT ck_address_target CHECK (customer IS NOT NULL OR contact IS NOT NULL)
);

CREATE TABLE crm.contact (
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
    contact_name TEXT NOT NULL,
    customer UUID NOT NULL,
    role TEXT,
    email TEXT,
    phone TEXT,
    is_primary BOOLEAN DEFAULT FALSE NOT NULL,
    notes TEXT,
    CONSTRAINT contact_pkey PRIMARY KEY (id),
    CONSTRAINT contact_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT contact_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT contact_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE crm.customer (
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
    customer_name TEXT NOT NULL,
    kind TEXT DEFAULT 'Company' NOT NULL,
    email TEXT,
    phone TEXT,
    tax_id TEXT,
    website TEXT,
    industry TEXT,
    status TEXT DEFAULT 'Lead' NOT NULL,
    tags TEXT,
    notes TEXT,
    CONSTRAINT customer_pkey PRIMARY KEY (id),
    CONSTRAINT ck_customer_kind CHECK (kind IN ('Company', 'Person')),
    CONSTRAINT ck_customer_status CHECK (status IN ('Lead', 'Active', 'Inactive')),
    CONSTRAINT customer_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT customer_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT customer_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE crm.lead (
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
    lead_name TEXT NOT NULL,
    company TEXT,
    email TEXT,
    phone TEXT,
    source TEXT,
    status TEXT DEFAULT 'New' NOT NULL,
    notes TEXT,
    converted_customer UUID,
    converted_contact UUID,
    converted_opportunity UUID,
    CONSTRAINT lead_pkey PRIMARY KEY (id),
    CONSTRAINT ck_lead_status CHECK (status IN ('New', 'Contacted', 'Qualified', 'Lost')),
    CONSTRAINT lead_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT lead_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT lead_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE crm.opportunity (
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
    opportunity_name TEXT NOT NULL,
    customer UUID NOT NULL,
    stage TEXT DEFAULT 'New' NOT NULL,
    expected_value NUMERIC,
    currency_code TEXT,
    expected_close_date DATE,
    probability NUMERIC,
    notes TEXT,
    CONSTRAINT opportunity_pkey PRIMARY KEY (id),
    CONSTRAINT ck_opportunity_expected_value_finite CHECK (expected_value > '-Infinity' AND expected_value < 'Infinity'),
    CONSTRAINT ck_opportunity_probability CHECK (probability IS NULL OR (probability >= 0 AND probability <= 100)),
    CONSTRAINT ck_opportunity_probability_finite CHECK (probability > '-Infinity' AND probability < 'Infinity'),
    CONSTRAINT ck_opportunity_stage CHECK (stage IN ('New', 'Qualified', 'Proposal', 'Negotiation', 'Won', 'Lost')),
    CONSTRAINT opportunity_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT opportunity_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT opportunity_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_address_contact_fk ON crm.address (tenant_id, contact, id);

CREATE INDEX ix_address_customer_fk ON crm.address (tenant_id, customer, id);

CREATE INDEX ix_address_tenant_id ON crm.address (tenant_id);

CREATE UNIQUE INDEX ix_address_tenant_id_id ON crm.address (tenant_id, id);

CREATE INDEX ix_address_tenant_id_modified ON crm.address (tenant_id, modified_at DESC, id);

CREATE INDEX ix_contact_customer_fk ON crm.contact (tenant_id, customer, id);

CREATE INDEX ix_contact_tenant_id ON crm.contact (tenant_id);

CREATE UNIQUE INDEX ix_contact_tenant_id_id ON crm.contact (tenant_id, id);

CREATE INDEX ix_contact_tenant_id_modified ON crm.contact (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_contact_primary_per_customer ON crm.contact (tenant_id, customer) WHERE is_primary AND deleted_at IS NULL;

CREATE INDEX ix_customer_tenant_id ON crm.customer (tenant_id);

CREATE UNIQUE INDEX ix_customer_tenant_id_id ON crm.customer (tenant_id, id);

CREATE INDEX ix_customer_tenant_id_modified ON crm.customer (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_customer_tenant_id_email ON crm.customer (tenant_id, (lower(email))) WHERE email IS NOT NULL AND deleted_at IS NULL;

CREATE INDEX ix_lead_converted_contact_fk ON crm.lead (tenant_id, converted_contact, id);

CREATE INDEX ix_lead_converted_customer_fk ON crm.lead (tenant_id, converted_customer, id);

CREATE INDEX ix_lead_converted_opportunity_fk ON crm.lead (tenant_id, converted_opportunity, id);

CREATE INDEX ix_lead_tenant_id ON crm.lead (tenant_id);

CREATE UNIQUE INDEX ix_lead_tenant_id_id ON crm.lead (tenant_id, id);

CREATE INDEX ix_lead_tenant_id_modified ON crm.lead (tenant_id, modified_at DESC, id);

CREATE INDEX ix_opportunity_customer_fk ON crm.opportunity (tenant_id, customer, id);

CREATE INDEX ix_opportunity_tenant_id ON crm.opportunity (tenant_id);

CREATE UNIQUE INDEX ix_opportunity_tenant_id_id ON crm.opportunity (tenant_id, id);

CREATE INDEX ix_opportunity_tenant_id_modified ON crm.opportunity (tenant_id, modified_at DESC, id);

ALTER TABLE crm.address ADD CONSTRAINT fk_address_contact FOREIGN KEY(tenant_id, contact) REFERENCES crm.contact (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE crm.address ADD CONSTRAINT fk_address_customer FOREIGN KEY(tenant_id, customer) REFERENCES crm.customer (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE crm.contact ADD CONSTRAINT fk_contact_customer FOREIGN KEY(tenant_id, customer) REFERENCES crm.customer (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE crm.lead ADD CONSTRAINT fk_lead_converted_contact FOREIGN KEY(tenant_id, converted_contact) REFERENCES crm.contact (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE crm.lead ADD CONSTRAINT fk_lead_converted_customer FOREIGN KEY(tenant_id, converted_customer) REFERENCES crm.customer (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE crm.lead ADD CONSTRAINT fk_lead_converted_opportunity FOREIGN KEY(tenant_id, converted_opportunity) REFERENCES crm.opportunity (tenant_id, id) ON DELETE RESTRICT;

ALTER TABLE crm.opportunity ADD CONSTRAINT fk_opportunity_customer FOREIGN KEY(tenant_id, customer) REFERENCES crm.customer (tenant_id, id) ON DELETE RESTRICT;
