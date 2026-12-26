-- payments: payment statement line
--
-- Generated from modules/payments/metadata by `erp db revision payments`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE payments.payment_entry ADD COLUMN statement_line UUID;

CREATE INDEX ix_payment_entry_statement_line_fk ON payments.payment_entry (tenant_id, statement_line, id);

ALTER TABLE payments.payment_entry ADD CONSTRAINT fk_payment_entry_statement_line FOREIGN KEY(tenant_id, statement_line) REFERENCES payments.bank_statement_line (tenant_id, id) ON DELETE SET NULL (statement_line);
