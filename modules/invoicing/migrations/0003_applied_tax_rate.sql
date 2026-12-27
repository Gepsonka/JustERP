-- invoicing: applied tax rate
--
-- Generated from modules/invoicing/metadata by `erp db revision invoicing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE invoicing.purchase_invoice_line ADD COLUMN applied_tax_rate NUMERIC;

ALTER TABLE invoicing.sales_invoice_line ADD COLUMN applied_tax_rate NUMERIC;

ALTER TABLE invoicing.purchase_invoice_line ADD CONSTRAINT ck_purchase_invoice_line_applied_tax_rate CHECK (applied_tax_rate >= 0 AND applied_tax_rate <= 100);

ALTER TABLE invoicing.purchase_invoice_line ADD CONSTRAINT ck_purchase_invoice_line_applied_tax_rate_finite CHECK (applied_tax_rate > '-Infinity' AND applied_tax_rate < 'Infinity');

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_applied_tax_rate CHECK (applied_tax_rate >= 0 AND applied_tax_rate <= 100);

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_applied_tax_rate_finite CHECK (applied_tax_rate > '-Infinity' AND applied_tax_rate < 'Infinity');
