-- purchasing: source ids are uuids
--
-- Generated from modules/purchasing/metadata by `erp db revision purchasing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

-- A value that is not a uuid stops the migration: see #501 for how to find it.

SET LOCAL lock_timeout = '5s';

ALTER TABLE purchasing.purchase_receipt_line ALTER COLUMN purchase_order_line TYPE UUID USING purchase_order_line::uuid;
