-- core: drop unused rights
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

-- Nothing asked for these two rights (#524).

SET LOCAL lock_timeout = '5s';

ALTER TABLE meta.permission DROP COLUMN can_import;

ALTER TABLE meta.permission DROP COLUMN can_report;
