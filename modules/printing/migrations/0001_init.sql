-- printing: init
--
-- Generated from modules/printing/metadata by `erp db revision printing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS printing;

CREATE TABLE printing.print_batch (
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
    entity_key TEXT NOT NULL,
    format_id UUID,
    format_version BIGINT DEFAULT 1 NOT NULL,
    mode TEXT DEFAULT 'combined' NOT NULL,
    status TEXT DEFAULT 'queued' NOT NULL,
    total BIGINT DEFAULT 0 NOT NULL,
    done_count BIGINT DEFAULT 0 NOT NULL,
    document_ids UUID[] NOT NULL,
    shown_fields JSONB DEFAULT '[]' NOT NULL,
    list_columns JSONB DEFAULT '[]' NOT NULL,
    result_key TEXT,
    result_size BIGINT,
    result_mime TEXT,
    error TEXT,
    finished_at TIMESTAMP WITH TIME ZONE,
    files_gone_at TIMESTAMP WITH TIME ZONE,
    requested_by UUID,
    CONSTRAINT print_batch_pkey PRIMARY KEY (id),
    CONSTRAINT ck_print_batch_done_count CHECK (done_count >= 0),
    CONSTRAINT ck_print_batch_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_print_batch_error CHECK (error IS NULL OR error IN ('template_error', 'too_heavy', 'out_of_memory', 'crashed', 'unavailable', 'no_file', 'expired')),
    CONSTRAINT ck_print_batch_format_version CHECK (format_version >= 1),
    CONSTRAINT ck_print_batch_list_columns_array CHECK (jsonb_typeof(list_columns) = 'array'),
    CONSTRAINT ck_print_batch_mode CHECK (mode IN ('combined', 'zip', 'list')),
    CONSTRAINT ck_print_batch_result_key_length CHECK (result_key IS NULL OR char_length(result_key) BETWEEN 1 AND 500),
    CONSTRAINT ck_print_batch_result_mime_length CHECK (result_mime IS NULL OR char_length(result_mime) BETWEEN 1 AND 100),
    CONSTRAINT ck_print_batch_result_size CHECK (result_size IS NULL OR result_size >= 0),
    CONSTRAINT ck_print_batch_shown_fields_array CHECK (jsonb_typeof(shown_fields) = 'array'),
    CONSTRAINT ck_print_batch_status CHECK (status IN ('queued', 'rendering', 'done', 'failed')),
    CONSTRAINT ck_print_batch_total CHECK (total >= 0),
    CONSTRAINT print_batch_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT print_batch_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT print_batch_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE printing.print_format (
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
    entity_key TEXT NOT NULL,
    title TEXT NOT NULL,
    template TEXT DEFAULT '' NOT NULL,
    header_html TEXT DEFAULT '' NOT NULL,
    footer_html TEXT DEFAULT '' NOT NULL,
    paper_size TEXT DEFAULT 'A4' NOT NULL,
    custom_width_mm BIGINT,
    custom_height_mm BIGINT,
    show_page_numbers BOOLEAN DEFAULT TRUE NOT NULL,
    header_first_page_html TEXT DEFAULT '' NOT NULL,
    footer_first_page_html TEXT DEFAULT '' NOT NULL,
    show_watermark BOOLEAN DEFAULT TRUE NOT NULL,
    orientation TEXT DEFAULT 'portrait' NOT NULL,
    margin_top_mm BIGINT DEFAULT 15 NOT NULL,
    margin_bottom_mm BIGINT DEFAULT 15 NOT NULL,
    margin_left_mm BIGINT DEFAULT 15 NOT NULL,
    margin_right_mm BIGINT DEFAULT 15 NOT NULL,
    is_default BOOLEAN DEFAULT FALSE NOT NULL,
    disabled BOOLEAN DEFAULT FALSE NOT NULL,
    is_system BOOLEAN DEFAULT FALSE NOT NULL,
    template_version BIGINT DEFAULT 1 NOT NULL,
    shipped_key TEXT,
    CONSTRAINT print_format_pkey PRIMARY KEY (id),
    CONSTRAINT ck_print_format_custom_dims CHECK (paper_size <> 'Custom'
        OR (
          custom_width_mm IS NOT NULL
          AND custom_height_mm IS NOT NULL
          AND custom_width_mm BETWEEN 50 AND 2000
          AND custom_height_mm BETWEEN 50 AND 2000
        )),
    CONSTRAINT ck_print_format_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_print_format_first_page_size CHECK (octet_length(header_first_page_html) <= 100000
        AND octet_length(footer_first_page_html) <= 100000),
    CONSTRAINT ck_print_format_footer_size CHECK (octet_length(footer_html) <= 100000),
    CONSTRAINT ck_print_format_header_size CHECK (octet_length(header_html) <= 100000),
    CONSTRAINT ck_print_format_margin_bottom CHECK (margin_bottom_mm BETWEEN 0 AND 100),
    CONSTRAINT ck_print_format_margin_left CHECK (margin_left_mm BETWEEN 0 AND 100),
    CONSTRAINT ck_print_format_margin_right CHECK (margin_right_mm BETWEEN 0 AND 100),
    CONSTRAINT ck_print_format_margin_top CHECK (margin_top_mm BETWEEN 0 AND 100),
    CONSTRAINT ck_print_format_orientation CHECK (orientation IN ('portrait', 'landscape')),
    CONSTRAINT ck_print_format_paper_size CHECK (paper_size IN ('A3', 'A4', 'A5', 'Letter', 'Legal', 'Custom')),
    CONSTRAINT ck_print_format_template_size CHECK (octet_length(template) <= 500000),
    CONSTRAINT ck_print_format_template_version CHECK (template_version >= 1),
    CONSTRAINT ck_print_format_title_length CHECK (char_length(title) BETWEEN 1 AND 200),
    CONSTRAINT print_format_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT print_format_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT print_format_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE printing.print_format_version (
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
    format_id UUID NOT NULL,
    version_number BIGINT DEFAULT 1 NOT NULL,
    entity_key TEXT NOT NULL,
    title TEXT NOT NULL,
    template TEXT DEFAULT '' NOT NULL,
    header_html TEXT DEFAULT '' NOT NULL,
    footer_html TEXT DEFAULT '' NOT NULL,
    header_first_page_html TEXT DEFAULT '' NOT NULL,
    footer_first_page_html TEXT DEFAULT '' NOT NULL,
    paper_size TEXT DEFAULT 'A4' NOT NULL,
    orientation TEXT DEFAULT 'portrait' NOT NULL,
    margin_top_mm BIGINT DEFAULT 15 NOT NULL,
    margin_bottom_mm BIGINT DEFAULT 15 NOT NULL,
    margin_left_mm BIGINT DEFAULT 15 NOT NULL,
    margin_right_mm BIGINT DEFAULT 15 NOT NULL,
    custom_width_mm BIGINT,
    custom_height_mm BIGINT,
    show_page_numbers BOOLEAN DEFAULT TRUE NOT NULL,
    show_watermark BOOLEAN DEFAULT TRUE NOT NULL,
    CONSTRAINT print_format_version_pkey PRIMARY KEY (id),
    CONSTRAINT ck_print_format_version_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_print_format_version_number CHECK (version_number >= 1),
    CONSTRAINT ck_print_format_version_template_size CHECK (octet_length(template) <= 500000),
    CONSTRAINT ck_print_format_version_title_length CHECK (char_length(title) BETWEEN 1 AND 200),
    CONSTRAINT print_format_version_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT print_format_version_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT print_format_version_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE printing.print_input (
    tenant_id UUID NOT NULL,
    print_id UUID NOT NULL,
    content JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT print_input_pkey PRIMARY KEY (tenant_id, print_id)
);

CREATE TABLE printing.print_job (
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
    entity_key TEXT NOT NULL,
    document_id UUID NOT NULL,
    document_version BIGINT DEFAULT 1 NOT NULL,
    format_version BIGINT DEFAULT 1 NOT NULL,
    status TEXT DEFAULT 'queued' NOT NULL,
    error TEXT,
    format_id UUID NOT NULL,
    shown_fields JSONB DEFAULT '[]' NOT NULL,
    requested_by UUID,
    pdf_key TEXT,
    pdf_size BIGINT,
    finished_at TIMESTAMP WITH TIME ZONE,
    files_gone_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT print_job_pkey PRIMARY KEY (id),
    CONSTRAINT ck_print_job_document_version CHECK (document_version >= 1),
    CONSTRAINT ck_print_job_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_print_job_error CHECK (error IS NULL OR error IN ('template_error', 'too_heavy', 'out_of_memory', 'crashed', 'unavailable', 'no_file', 'expired')),
    CONSTRAINT ck_print_job_format_version CHECK (format_version >= 1),
    CONSTRAINT ck_print_job_pdf_key_length CHECK (pdf_key IS NULL OR char_length(pdf_key) BETWEEN 1 AND 500),
    CONSTRAINT ck_print_job_pdf_size CHECK (pdf_size IS NULL OR pdf_size >= 0),
    CONSTRAINT ck_print_job_shown_fields_array CHECK (jsonb_typeof(shown_fields) = 'array'),
    CONSTRAINT ck_print_job_status CHECK (status IN ('queued', 'rendering', 'done', 'failed')),
    CONSTRAINT print_job_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT print_job_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT print_job_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE printing.print_log (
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
    entity_key TEXT NOT NULL,
    document_id UUID,
    format_id UUID,
    format_version BIGINT DEFAULT 1 NOT NULL,
    output_kind TEXT DEFAULT 'pdf' NOT NULL,
    requested_by UUID,
    CONSTRAINT print_log_pkey PRIMARY KEY (id),
    CONSTRAINT ck_print_log_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_print_log_format_version CHECK (format_version >= 1),
    CONSTRAINT ck_print_log_output_kind CHECK (output_kind IN ('pdf', 'html', 'email')),
    CONSTRAINT print_log_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT print_log_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT print_log_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_print_batch_format_id_fk ON printing.print_batch (tenant_id, format_id, id);

CREATE INDEX ix_print_batch_requester ON printing.print_batch (tenant_id, requested_by, created_at DESC, id DESC);

CREATE INDEX ix_print_batch_tenant_id ON printing.print_batch (tenant_id);

CREATE UNIQUE INDEX ix_print_batch_tenant_id_id ON printing.print_batch (tenant_id, id);

CREATE INDEX ix_print_batch_tenant_id_modified ON printing.print_batch (tenant_id, modified_at DESC, id);

CREATE INDEX ix_print_batch_tenant_status ON printing.print_batch (tenant_id, status) WHERE deleted_at IS NULL;

CREATE INDEX ix_print_format_tenant_id ON printing.print_format (tenant_id);

CREATE UNIQUE INDEX ix_print_format_tenant_id_id ON printing.print_format (tenant_id, id);

CREATE INDEX ix_print_format_tenant_id_modified ON printing.print_format (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_print_format_one_default ON printing.print_format (tenant_id, entity_key) WHERE is_default AND deleted_at IS NULL;

CREATE UNIQUE INDEX uq_print_format_shipped_key ON printing.print_format (tenant_id, shipped_key) WHERE shipped_key IS NOT NULL AND deleted_at IS NULL;

CREATE UNIQUE INDEX uq_print_format_tenant_entity_title ON printing.print_format (tenant_id, entity_key, title) WHERE deleted_at IS NULL;

CREATE INDEX ix_print_format_version_lookup ON printing.print_format_version (tenant_id, format_id, version_number);

CREATE INDEX ix_print_format_version_tenant_id ON printing.print_format_version (tenant_id);

CREATE UNIQUE INDEX ix_print_format_version_tenant_id_id ON printing.print_format_version (tenant_id, id);

CREATE INDEX ix_print_format_version_tenant_id_modified ON printing.print_format_version (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_print_format_version_format_version ON printing.print_format_version (tenant_id, format_id, version_number) WHERE deleted_at IS NULL;

CREATE INDEX ix_print_job_format_id_fk ON printing.print_job (tenant_id, format_id, id);

CREATE INDEX ix_print_job_requester ON printing.print_job (tenant_id, requested_by, created_at DESC, id DESC);

CREATE INDEX ix_print_job_tenant_id ON printing.print_job (tenant_id);

CREATE UNIQUE INDEX ix_print_job_tenant_id_id ON printing.print_job (tenant_id, id);

CREATE INDEX ix_print_job_tenant_id_modified ON printing.print_job (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_print_job_idempotent ON printing.print_job (tenant_id, entity_key, document_id, format_id, document_version, format_version, requested_by, (md5(shown_fields::TEXT))) WHERE status IN ('queued', 'rendering', 'done') AND deleted_at IS NULL;

CREATE INDEX ix_print_log_tenant_entity ON printing.print_log (tenant_id, entity_key) WHERE deleted_at IS NULL;

CREATE INDEX ix_print_log_tenant_id ON printing.print_log (tenant_id);

CREATE UNIQUE INDEX ix_print_log_tenant_id_id ON printing.print_log (tenant_id, id);

CREATE INDEX ix_print_log_tenant_id_modified ON printing.print_log (tenant_id, modified_at DESC, id);

CREATE INDEX ix_print_log_tenant_requested ON printing.print_log (tenant_id, requested_by) WHERE deleted_at IS NULL;

ALTER TABLE printing.print_batch ADD CONSTRAINT fk_print_batch_format_id FOREIGN KEY(tenant_id, format_id) REFERENCES printing.print_format (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE printing.print_format_version ADD CONSTRAINT fk_print_format_version_format_id FOREIGN KEY(tenant_id, format_id) REFERENCES printing.print_format (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE printing.print_job ADD CONSTRAINT fk_print_job_format_id FOREIGN KEY(tenant_id, format_id) REFERENCES printing.print_format (tenant_id, id) ON DELETE RESTRICT;
