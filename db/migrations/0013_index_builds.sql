-- core: index builds
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE core.managed_index ADD COLUMN build_after TIMESTAMP WITH TIME ZONE;

ALTER TABLE core.managed_index ADD COLUMN build_attempts INTEGER DEFAULT 0 NOT NULL;

ALTER TABLE core.managed_index ADD COLUMN build_claimed_until TIMESTAMP WITH TIME ZONE;

ALTER TABLE core.managed_index ADD COLUMN build_error TEXT;

ALTER TABLE core.managed_index ADD COLUMN drop_after TIMESTAMP WITH TIME ZONE;
