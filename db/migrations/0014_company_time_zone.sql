-- core: company time zone
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE core.company ADD COLUMN time_zone TEXT;

ALTER TABLE core.company ADD CONSTRAINT ck_company_time_zone_length CHECK (char_length(time_zone) BETWEEN 1 AND 64);
