-- webhooks: copies of records
--
-- Generated from modules/webhooks/metadata by `erp db revision webhooks`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE webhooks.delivery_log ADD COLUMN records TEXT[] DEFAULT ARRAY[]::TEXT[] NOT NULL;

ALTER TABLE webhooks.delivery_log ADD COLUMN emptied_at TIMESTAMP WITH TIME ZONE;
