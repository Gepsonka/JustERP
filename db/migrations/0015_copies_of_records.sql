-- core: copies of records
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE events.dead_letters ADD COLUMN records TEXT[] DEFAULT '{}' NOT NULL;

ALTER TABLE events.dead_letters ADD COLUMN emptied_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE events.outbox ADD COLUMN records TEXT[] DEFAULT '{}' NOT NULL;

ALTER TABLE events.outbox ADD COLUMN emptied_at TIMESTAMP WITH TIME ZONE;
