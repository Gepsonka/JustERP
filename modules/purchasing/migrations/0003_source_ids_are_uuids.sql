-- purchasing: source ids are uuids
--
-- Generated from modules/purchasing/metadata by `erp db revision purchasing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

-- A value that is not an id stops the migration. Find it first with
-- NOT pg_input_is_valid(<column>, 'uuid').

SET LOCAL lock_timeout = '5s';

ALTER TABLE purchasing.purchase_receipt_line ALTER COLUMN purchase_order_line TYPE UUID USING purchase_order_line::UUID;
