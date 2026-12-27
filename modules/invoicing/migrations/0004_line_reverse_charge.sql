-- invoicing: line reverse charge
--
-- Generated from modules/invoicing/metadata by `erp db revision invoicing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE invoicing.purchase_invoice_line ADD COLUMN reverse_charge BOOLEAN DEFAULT FALSE NOT NULL;

ALTER TABLE invoicing.sales_invoice_line ADD COLUMN reverse_charge BOOLEAN DEFAULT FALSE NOT NULL;
