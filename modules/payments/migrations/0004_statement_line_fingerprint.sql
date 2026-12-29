-- payments: statement line fingerprint
--
-- Generated from modules/payments/metadata by `erp db revision payments`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE payments.payment_entry ADD COLUMN statement_line_fingerprint TEXT;

CREATE INDEX ix_payment_entry_statement_line_fingerprint ON payments.payment_entry (tenant_id, statement_line_fingerprint);
