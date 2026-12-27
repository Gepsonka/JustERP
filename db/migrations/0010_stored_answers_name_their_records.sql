-- core: stored answers name their records
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE core.idempotency_key DROP CONSTRAINT ck_idempotency_key_response_complete;

ALTER TABLE core.idempotency_key ADD COLUMN records TEXT[];

ALTER TABLE core.idempotency_key ADD COLUMN erasures_before INTEGER DEFAULT 0 NOT NULL;

ALTER TABLE core.idempotency_key ALTER COLUMN fingerprint DROP NOT NULL;

-- Nobody can tell which records an answer from before this migration holds, so
-- its content goes. Its key stays used.
UPDATE core.idempotency_key SET response_body = NULL, fingerprint = NULL, records = '{}' WHERE status_code IS NOT NULL;

ALTER TABLE core.tenant ADD COLUMN erasures INTEGER DEFAULT 0 NOT NULL;

ALTER TABLE core.idempotency_key ADD CONSTRAINT ck_idempotency_key_response_complete CHECK ((status_code IS NULL AND records IS NULL AND response_body IS NULL AND fingerprint IS NOT NULL) OR (status_code IS NOT NULL AND records IS NOT NULL AND (response_body IS NULL) = (fingerprint IS NULL)));

CREATE INDEX ix_idempotency_key_records ON core.idempotency_key USING gin (records);
