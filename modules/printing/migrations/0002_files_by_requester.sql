-- printing: files by requester
--
-- Generated from modules/printing/metadata by `erp db revision printing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE INDEX ix_print_batch_requester ON printing.print_batch (tenant_id, requested_by, created_at DESC, id DESC);

CREATE INDEX ix_print_job_requester ON printing.print_job (tenant_id, requested_by, created_at DESC, id DESC);
