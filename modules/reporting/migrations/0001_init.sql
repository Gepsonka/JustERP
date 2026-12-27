-- reporting: init
--
-- Generated from modules/reporting/metadata by `erp db revision reporting`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS reporting;

CREATE TABLE reporting.dashboard (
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
    layout JSONB DEFAULT '{"widgets": []}' NOT NULL,
    allowed_roles JSONB DEFAULT '[]' NOT NULL,
    CONSTRAINT dashboard_pkey PRIMARY KEY (id),
    CONSTRAINT ck_dashboard_allowed_roles_array CHECK (jsonb_typeof(allowed_roles) = 'array'),
    CONSTRAINT ck_dashboard_layout_object CHECK (jsonb_typeof(layout) = 'object'),
    CONSTRAINT ck_dashboard_title_length CHECK (char_length(title) BETWEEN 1 AND 200),
    CONSTRAINT dashboard_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT dashboard_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT dashboard_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE reporting.report (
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
    kind TEXT DEFAULT 'builder' NOT NULL,
    entity_key TEXT NOT NULL,
    query_name TEXT,
    definition JSONB DEFAULT '{}' NOT NULL,
    allowed_roles JSONB DEFAULT '[]' NOT NULL,
    CONSTRAINT report_pkey PRIMARY KEY (id),
    CONSTRAINT ck_report_allowed_roles_array CHECK (jsonb_typeof(allowed_roles) = 'array'),
    CONSTRAINT ck_report_definition_object CHECK (jsonb_typeof(definition) = 'object'),
    CONSTRAINT ck_report_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_report_kind CHECK (kind IN ('builder', 'query')),
    CONSTRAINT ck_report_kind_pointer CHECK ((kind = 'query' AND query_name IS NOT NULL)
        OR (kind = 'builder' AND query_name IS NULL)),
    CONSTRAINT ck_report_query_name_length CHECK (query_name IS NULL OR char_length(query_name) BETWEEN 1 AND 300),
    CONSTRAINT ck_report_title_length CHECK (char_length(title) BETWEEN 1 AND 200),
    CONSTRAINT report_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT report_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT report_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE reporting.report_run (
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
    kind TEXT DEFAULT 'run' NOT NULL,
    format TEXT DEFAULT 'csv' NOT NULL,
    status TEXT DEFAULT 'pending' NOT NULL,
    result_key TEXT,
    result_size BIGINT,
    total_rows BIGINT DEFAULT 0 NOT NULL,
    report_id UUID,
    query_name TEXT,
    requested_by UUID,
    language TEXT DEFAULT 'en' NOT NULL,
    found_rows BIGINT,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    file_gone_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT report_run_pkey PRIMARY KEY (id),
    CONSTRAINT ck_report_run_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_report_run_format CHECK (format IN ('csv', 'xlsx', 'pdf')),
    CONSTRAINT ck_report_run_kind CHECK (kind IN ('run', 'export')),
    CONSTRAINT ck_report_run_query_name_length CHECK (query_name IS NULL OR char_length(query_name) BETWEEN 1 AND 300),
    CONSTRAINT ck_report_run_result_key_length CHECK (result_key IS NULL OR char_length(result_key) BETWEEN 1 AND 500),
    CONSTRAINT ck_report_run_result_size CHECK (result_size IS NULL OR result_size >= 0),
    CONSTRAINT ck_report_run_status CHECK (status IN ('pending', 'running', 'done', 'failed', 'expired')),
    CONSTRAINT ck_report_run_target CHECK (report_id IS NULL OR query_name IS NULL),
    CONSTRAINT ck_report_run_total_rows CHECK (total_rows >= 0),
    CONSTRAINT report_run_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT report_run_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT report_run_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE reporting.run_content (
    tenant_id UUID NOT NULL,
    run_id UUID NOT NULL,
    params JSONB DEFAULT '{}' NOT NULL,
    definition JSONB DEFAULT '{}' NOT NULL,
    shown JSONB DEFAULT '{}' NOT NULL,
    error TEXT,
    CONSTRAINT run_content_pkey PRIMARY KEY (tenant_id, run_id),
    CONSTRAINT ck_run_content_definition_object CHECK (jsonb_typeof(definition) = 'object'),
    CONSTRAINT ck_run_content_params_object CHECK (jsonb_typeof(params) = 'object'),
    CONSTRAINT ck_run_content_shown_object CHECK (jsonb_typeof(shown) = 'object')
);

CREATE INDEX ix_dashboard_tenant_id ON reporting.dashboard (tenant_id);

CREATE UNIQUE INDEX ix_dashboard_tenant_id_id ON reporting.dashboard (tenant_id, id);

CREATE INDEX ix_dashboard_tenant_id_modified ON reporting.dashboard (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_dashboard_tenant_id_title ON reporting.dashboard (tenant_id, title) WHERE deleted_at IS NULL;

CREATE INDEX ix_report_tenant_id ON reporting.report (tenant_id);

CREATE UNIQUE INDEX ix_report_tenant_id_id ON reporting.report (tenant_id, id);

CREATE INDEX ix_report_tenant_id_modified ON reporting.report (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_report_tenant_id_title ON reporting.report (tenant_id, title) WHERE deleted_at IS NULL;

CREATE INDEX ix_report_run_recent ON reporting.report_run (tenant_id, created_at DESC);

CREATE INDEX ix_report_run_report_id_fk ON reporting.report_run (tenant_id, report_id, id);

CREATE INDEX ix_report_run_requester ON reporting.report_run (tenant_id, requested_by, created_at DESC, id DESC);

CREATE INDEX ix_report_run_tenant_id ON reporting.report_run (tenant_id);

CREATE UNIQUE INDEX ix_report_run_tenant_id_id ON reporting.report_run (tenant_id, id);

CREATE INDEX ix_report_run_tenant_id_modified ON reporting.report_run (tenant_id, modified_at DESC, id);

ALTER TABLE reporting.report_run ADD CONSTRAINT fk_report_run_report_id FOREIGN KEY(tenant_id, report_id) REFERENCES reporting.report (tenant_id, id) ON DELETE SET NULL (report_id);
