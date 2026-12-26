-- invoicing: line discount
--
-- Generated from modules/invoicing/metadata by `erp db revision invoicing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE invoicing.purchase_invoice_line ADD COLUMN tax_amount NUMERIC;

ALTER TABLE invoicing.sales_invoice ADD COLUMN discount_total NUMERIC DEFAULT 0 NOT NULL;

ALTER TABLE invoicing.sales_invoice_line ADD COLUMN discount_percent NUMERIC DEFAULT 0 NOT NULL;

ALTER TABLE invoicing.sales_invoice_line ADD COLUMN discount_amount NUMERIC DEFAULT 0 NOT NULL;

ALTER TABLE invoicing.sales_invoice_line ADD COLUMN tax_amount NUMERIC;

ALTER TABLE invoicing.purchase_invoice_line ADD CONSTRAINT ck_purchase_invoice_line_tax_amount CHECK (tax_amount >= 0 AND tax_amount < 10000000000000000);

ALTER TABLE invoicing.purchase_invoice_line ADD CONSTRAINT ck_purchase_invoice_line_tax_amount_finite CHECK (tax_amount > '-Infinity' AND tax_amount < 'Infinity');

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_discount_total CHECK (discount_total >= 0 AND discount_total < 10000000000000000);

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_discount_total_finite CHECK (discount_total > '-Infinity' AND discount_total < 'Infinity');

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_discount_amount CHECK (discount_amount >= 0 AND discount_amount < 10000000000000000);

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_discount_amount_finite CHECK (discount_amount > '-Infinity' AND discount_amount < 'Infinity');

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_discount_percent CHECK (discount_percent >= 0 AND discount_percent <= 100);

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_discount_percent_finite CHECK (discount_percent > '-Infinity' AND discount_percent < 'Infinity');

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_tax_amount CHECK (tax_amount >= 0 AND tax_amount < 10000000000000000);

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_tax_amount_finite CHECK (tax_amount > '-Infinity' AND tax_amount < 'Infinity');
