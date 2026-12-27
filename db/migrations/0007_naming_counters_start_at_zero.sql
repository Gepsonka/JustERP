-- core: naming counters start at zero
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

-- 0 is a counter that a request has locked and taken no number from (#502).

SET LOCAL lock_timeout = '5s';

ALTER TABLE core.naming_counter DROP CONSTRAINT ck_naming_counter_last_value;

ALTER TABLE core.naming_counter ADD CONSTRAINT ck_naming_counter_last_value CHECK (last_value >= 0);
