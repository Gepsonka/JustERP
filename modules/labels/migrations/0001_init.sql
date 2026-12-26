-- labels: init
--
-- Generated from modules/labels/metadata by `erp db revision labels`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS labels;

CREATE TABLE labels.label_stock (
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
    title TEXT NOT NULL,
    kind TEXT DEFAULT 'roll' NOT NULL,
    width_mm NUMERIC NOT NULL,
    height_mm NUMERIC NOT NULL,
    columns BIGINT DEFAULT 1 NOT NULL,
    orientation TEXT DEFAULT 'portrait' NOT NULL,
    gap_mm NUMERIC DEFAULT 3 NOT NULL,
    page_size TEXT DEFAULT 'A4' NOT NULL,
    rows BIGINT DEFAULT 1 NOT NULL,
    margin_top_mm NUMERIC DEFAULT 0 NOT NULL,
    margin_left_mm NUMERIC DEFAULT 0 NOT NULL,
    pitch_x_mm NUMERIC DEFAULT 0 NOT NULL,
    pitch_y_mm NUMERIC DEFAULT 0 NOT NULL,
    disabled BOOLEAN DEFAULT FALSE NOT NULL,
    seed_key TEXT,
    CONSTRAINT label_stock_pkey PRIMARY KEY (id),
    CONSTRAINT ck_label_stock_gap_mm_finite CHECK (gap_mm > '-Infinity' AND gap_mm < 'Infinity'),
    CONSTRAINT ck_label_stock_grid CHECK (columns >= 1 AND rows >= 1),
    CONSTRAINT ck_label_stock_height_mm_finite CHECK (height_mm > '-Infinity' AND height_mm < 'Infinity'),
    CONSTRAINT ck_label_stock_kind CHECK (kind IN ('roll', 'sheet')),
    CONSTRAINT ck_label_stock_margin_left_mm_finite CHECK (margin_left_mm > '-Infinity' AND margin_left_mm < 'Infinity'),
    CONSTRAINT ck_label_stock_margin_top_mm_finite CHECK (margin_top_mm > '-Infinity' AND margin_top_mm < 'Infinity'),
    CONSTRAINT ck_label_stock_orientation CHECK (orientation IN ('portrait', 'landscape')),
    CONSTRAINT ck_label_stock_page_size CHECK (page_size IN ('A4', 'Letter')),
    CONSTRAINT ck_label_stock_pitch_x_mm_finite CHECK (pitch_x_mm > '-Infinity' AND pitch_x_mm < 'Infinity'),
    CONSTRAINT ck_label_stock_pitch_y_mm_finite CHECK (pitch_y_mm > '-Infinity' AND pitch_y_mm < 'Infinity'),
    CONSTRAINT ck_label_stock_size CHECK (width_mm > 0 AND height_mm > 0),
    CONSTRAINT ck_label_stock_title_length CHECK (char_length(title) BETWEEN 1 AND 200),
    CONSTRAINT ck_label_stock_width_mm_finite CHECK (width_mm > '-Infinity' AND width_mm < 'Infinity'),
    CONSTRAINT label_stock_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT label_stock_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT label_stock_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE labels.label_template (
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
    title TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    base_key TEXT,
    content JSONB DEFAULT '{}' NOT NULL,
    disabled BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT label_template_pkey PRIMARY KEY (id),
    CONSTRAINT ck_label_template_content_object CHECK (jsonb_typeof(content) = 'object'),
    CONSTRAINT ck_label_template_title_length CHECK (char_length(title) BETWEEN 1 AND 200),
    CONSTRAINT label_template_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT label_template_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT label_template_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE labels.print_job (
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
    requested_by UUID NOT NULL,
    entity_key TEXT NOT NULL,
    document_ids UUID[] NOT NULL,
    sources JSONB DEFAULT '{}' NOT NULL,
    template_key TEXT NOT NULL,
    template_title TEXT NOT NULL,
    stock_title TEXT NOT NULL,
    format TEXT NOT NULL,
    dpi BIGINT,
    label_count BIGINT NOT NULL,
    status TEXT DEFAULT 'queued' NOT NULL,
    pinned JSONB DEFAULT '{}' NOT NULL,
    warnings JSONB DEFAULT '[]' NOT NULL,
    error TEXT,
    result_key TEXT,
    result_size BIGINT,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT print_job_pkey PRIMARY KEY (id),
    CONSTRAINT ck_print_job_dpi CHECK (dpi IS NULL OR dpi IN (203, 300)),
    CONSTRAINT ck_print_job_format CHECK (format IN ('pdf', 'zpl')),
    CONSTRAINT ck_print_job_label_count CHECK (label_count >= 1),
    CONSTRAINT ck_print_job_status CHECK (status IN ('queued', 'rendering', 'done', 'failed')),
    CONSTRAINT print_job_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT print_job_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT print_job_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_label_stock_tenant_id ON labels.label_stock (tenant_id);

CREATE UNIQUE INDEX ix_label_stock_tenant_id_id ON labels.label_stock (tenant_id, id);

CREATE INDEX ix_label_stock_tenant_id_modified ON labels.label_stock (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_label_stock_tenant_id_title ON labels.label_stock (tenant_id, title) WHERE deleted_at IS NULL;

CREATE INDEX ix_label_template_entity ON labels.label_template (tenant_id, entity_key) WHERE deleted_at IS NULL;

CREATE INDEX ix_label_template_tenant_id ON labels.label_template (tenant_id);

CREATE UNIQUE INDEX ix_label_template_tenant_id_id ON labels.label_template (tenant_id, id);

CREATE INDEX ix_label_template_tenant_id_modified ON labels.label_template (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_label_template_base_key ON labels.label_template (tenant_id, base_key) WHERE deleted_at IS NULL AND base_key IS NOT NULL;

CREATE INDEX ix_print_job_created ON labels.print_job (tenant_id, created_at);

CREATE INDEX ix_print_job_tenant_id ON labels.print_job (tenant_id);

CREATE UNIQUE INDEX ix_print_job_tenant_id_id ON labels.print_job (tenant_id, id);

CREATE INDEX ix_print_job_tenant_id_modified ON labels.print_job (tenant_id, modified_at DESC, id);
