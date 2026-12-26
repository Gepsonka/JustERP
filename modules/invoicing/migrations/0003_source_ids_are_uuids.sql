-- invoicing: source ids are uuids
--
-- Generated from modules/invoicing/metadata by `erp db revision invoicing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

-- A value that is not an id stops the migration. Find it first with
-- NOT pg_input_is_valid(<column>, 'uuid').

SET LOCAL lock_timeout = '5s';

ALTER TABLE invoicing.purchase_invoice ALTER COLUMN purchase_order TYPE UUID USING purchase_order::UUID;

ALTER TABLE invoicing.purchase_invoice ALTER COLUMN purchase_receipt TYPE UUID USING purchase_receipt::UUID;

ALTER TABLE invoicing.purchase_invoice_line ALTER COLUMN purchase_order_line TYPE UUID USING purchase_order_line::UUID;

ALTER TABLE invoicing.purchase_invoice_line ALTER COLUMN purchase_receipt_line TYPE UUID USING purchase_receipt_line::UUID;

ALTER TABLE invoicing.sales_invoice ALTER COLUMN sales_order TYPE UUID USING sales_order::UUID;

ALTER TABLE invoicing.sales_invoice ALTER COLUMN delivery_note TYPE UUID USING delivery_note::UUID;

ALTER TABLE invoicing.sales_invoice_line ALTER COLUMN sales_order_line TYPE UUID USING sales_order_line::UUID;

ALTER TABLE invoicing.sales_invoice_line ALTER COLUMN delivery_note_line TYPE UUID USING delivery_note_line::UUID;
