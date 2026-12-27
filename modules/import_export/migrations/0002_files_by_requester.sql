-- import_export: files by requester
--
-- Generated from modules/import_export/metadata by `erp db revision import_export`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE INDEX ix_transfer_job_requester ON import_export.transfer_job (tenant_id, requested_by, created_at DESC, id DESC);
