-- import_export: init
--
-- Generated from modules/import_export/metadata by `erp db revision import_export`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS import_export;

CREATE TABLE import_export.transfer_job (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    kind TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    status TEXT DEFAULT 'preview' NOT NULL,
    requested_by UUID NOT NULL,
    params JSONB DEFAULT '{}' NOT NULL,
    file_name TEXT,
    content_type TEXT,
    file_data BYTEA,
    result_name TEXT,
    result_type TEXT,
    result_data BYTEA,
    shown JSONB DEFAULT '{}' NOT NULL,
    total_rows BIGINT DEFAULT 0 NOT NULL,
    done_rows BIGINT DEFAULT 0 NOT NULL,
    failed_rows BIGINT DEFAULT 0 NOT NULL,
    summary JSONB DEFAULT '{}' NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT transfer_job_pkey PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_transfer_job_done_rows_nonnegative CHECK (done_rows >= 0),
    CONSTRAINT ck_transfer_job_entity_key_length CHECK (char_length(entity_key) BETWEEN 1 AND 300),
    CONSTRAINT ck_transfer_job_failed_rows_nonnegative CHECK (failed_rows >= 0),
    CONSTRAINT ck_transfer_job_file_size CHECK (file_data IS NULL OR octet_length(file_data) <= 10 * 1024 * 1024),
    CONSTRAINT ck_transfer_job_kind CHECK (kind IN ('import', 'export')),
    CONSTRAINT ck_transfer_job_params_object CHECK (jsonb_typeof(params) = 'object'),
    CONSTRAINT ck_transfer_job_result_size CHECK (result_data IS NULL OR octet_length(result_data) <= 25 * 1024 * 1024),
    CONSTRAINT ck_transfer_job_status CHECK (status IN ('preview', 'pending', 'running', 'done', 'failed', 'expired')),
    CONSTRAINT ck_transfer_job_summary_object CHECK (jsonb_typeof(summary) = 'object'),
    CONSTRAINT ck_transfer_job_total_rows_nonnegative CHECK (total_rows >= 0)
);

CREATE INDEX ix_transfer_job_recent ON import_export.transfer_job (tenant_id, created_at DESC);

CREATE INDEX ix_transfer_job_requester ON import_export.transfer_job (tenant_id, requested_by, created_at DESC, id DESC);

CREATE INDEX ix_transfer_job_status ON import_export.transfer_job (tenant_id, status);
