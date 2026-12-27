-- payments: invoice bank account
--
-- Generated from modules/payments/metadata by `erp db revision payments`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE payments.bank_account ADD COLUMN bic TEXT;

ALTER TABLE payments.bank_account ADD COLUMN invoice_default BOOLEAN DEFAULT FALSE NOT NULL;

CREATE UNIQUE INDEX uq_bank_account_invoice_default ON payments.bank_account (tenant_id, currency_code) WHERE invoice_default AND active AND deleted_at IS NULL;
