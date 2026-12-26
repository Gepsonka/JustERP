-- sales: delivery line amounts
--
-- Generated from modules/sales/metadata by `erp db revision sales`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE sales.delivery_note_line ADD COLUMN discount_amount NUMERIC;

ALTER TABLE sales.delivery_note_line ADD COLUMN tax_amount NUMERIC;

ALTER TABLE sales.delivery_note_line ADD CONSTRAINT ck_delivery_note_line_discount_amount_finite CHECK (discount_amount > '-Infinity' AND discount_amount < 'Infinity');

ALTER TABLE sales.delivery_note_line ADD CONSTRAINT ck_delivery_note_line_tax_amount_finite CHECK (tax_amount > '-Infinity' AND tax_amount < 'Infinity');
