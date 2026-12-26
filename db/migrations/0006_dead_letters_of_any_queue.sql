-- core: dead letters of any queue
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE events.dead_letters DROP CONSTRAINT ck_dead_letters_queue;
