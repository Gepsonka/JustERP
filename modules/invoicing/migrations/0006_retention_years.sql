-- invoicing: retention years
--
-- Generated from modules/invoicing/metadata by `erp db revision invoicing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE invoicing.invoice_settings ADD COLUMN retention_years BIGINT DEFAULT 10 NOT NULL;

ALTER TABLE invoicing.invoice_settings ADD CONSTRAINT ck_invoice_settings_retention_years CHECK (retention_years BETWEEN 1 AND 100);
