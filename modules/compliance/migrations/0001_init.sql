-- compliance: init
--
-- Generated from modules/compliance/metadata by `erp db revision compliance`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS compliance;

CREATE TABLE compliance.anonymization_log (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    run_id UUID NOT NULL,
    requested_by UUID NOT NULL,
    scope JSONB DEFAULT '{}' NOT NULL,
    entity_key TEXT NOT NULL,
    document_id UUID,
    rows_affected BIGINT DEFAULT 0 NOT NULL,
    fields TEXT[] DEFAULT ARRAY[]::TEXT[] NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT anonymization_log_pkey PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_anonymization_log_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_anonymization_log_rows_nonnegative CHECK (rows_affected >= 0),
    CONSTRAINT ck_anonymization_log_scope_object CHECK (jsonb_typeof(scope) = 'object')
);

CREATE TABLE compliance.anonymization_run (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    requested_by UUID NOT NULL,
    scope JSONB DEFAULT '{}' NOT NULL,
    preview JSONB,
    preview_hash TEXT,
    confirmation TEXT,
    status TEXT DEFAULT 'preview' NOT NULL,
    cancel_requested BOOLEAN DEFAULT FALSE NOT NULL,
    result JSONB,
    error TEXT,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT anonymization_run_pkey PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_anonymization_run_preview_object CHECK (preview IS NULL OR jsonb_typeof(preview) = 'object'),
    CONSTRAINT ck_anonymization_run_result_object CHECK (result IS NULL OR jsonb_typeof(result) = 'object'),
    CONSTRAINT ck_anonymization_run_scope_object CHECK (jsonb_typeof(scope) = 'object'),
    CONSTRAINT ck_anonymization_run_status CHECK (status IN ('preview', 'running', 'done', 'failed', 'cancelled'))
);

CREATE TABLE compliance.export_job (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    kind TEXT NOT NULL,
    status TEXT DEFAULT 'queued' NOT NULL,
    requested_by UUID NOT NULL,
    params JSONB DEFAULT '{}' NOT NULL,
    total_entities BIGINT DEFAULT 0 NOT NULL,
    done_entities BIGINT DEFAULT 0 NOT NULL,
    row_counts JSONB DEFAULT '{}' NOT NULL,
    manifest JSONB,
    storage_key TEXT,
    result_data BYTEA,
    result_name TEXT,
    file_size BIGINT,
    file_sha256 TEXT,
    download_count BIGINT DEFAULT 0 NOT NULL,
    max_downloads BIGINT,
    cancel_requested BOOLEAN DEFAULT FALSE NOT NULL,
    error TEXT,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT export_job_pkey PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_export_job_done_entities_nonnegative CHECK (done_entities >= 0),
    CONSTRAINT ck_export_job_download_count_nonnegative CHECK (download_count >= 0),
    CONSTRAINT ck_export_job_file_size_nonnegative CHECK (file_size IS NULL OR file_size >= 0),
    CONSTRAINT ck_export_job_kind CHECK (kind IN ('full', 'subject')),
    CONSTRAINT ck_export_job_manifest_object CHECK (manifest IS NULL OR jsonb_typeof(manifest) = 'object'),
    CONSTRAINT ck_export_job_max_downloads_positive CHECK (max_downloads IS NULL OR max_downloads >= 1),
    CONSTRAINT ck_export_job_params_object CHECK (jsonb_typeof(params) = 'object'),
    CONSTRAINT ck_export_job_result_size CHECK (result_data IS NULL OR octet_length(result_data) <= 10 * 1024 * 1024),
    CONSTRAINT ck_export_job_row_counts_object CHECK (jsonb_typeof(row_counts) = 'object'),
    CONSTRAINT ck_export_job_status CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled', 'expired')),
    CONSTRAINT ck_export_job_total_entities_nonnegative CHECK (total_entities >= 0)
);

CREATE INDEX ix_anonymization_log_run_id_fk ON compliance.anonymization_log (tenant_id, run_id, id);

CREATE INDEX ix_anonymization_log_tenant_created ON compliance.anonymization_log (tenant_id, created_at DESC);

CREATE INDEX ix_anonymization_run_tenant_status ON compliance.anonymization_run (tenant_id, status, created_at DESC);

CREATE INDEX ix_export_job_tenant_status ON compliance.export_job (tenant_id, status, created_at DESC);

ALTER TABLE compliance.anonymization_log ADD CONSTRAINT fk_anonymization_log_run_id FOREIGN KEY(tenant_id, run_id) REFERENCES compliance.anonymization_run (tenant_id, id) ON DELETE CASCADE;
