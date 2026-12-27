-- core: company details
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE core.company ADD COLUMN address_line1 TEXT;

ALTER TABLE core.company ADD COLUMN address_line2 TEXT;

ALTER TABLE core.company ADD COLUMN city TEXT;

ALTER TABLE core.company ADD COLUMN postal_code TEXT;

ALTER TABLE core.company ADD COLUMN tax_id TEXT;

ALTER TABLE core.company ADD COLUMN vat_id TEXT;

ALTER TABLE core.company ADD COLUMN registration_number TEXT;

ALTER TABLE core.company ADD COLUMN email TEXT;

ALTER TABLE core.company ADD COLUMN phone TEXT;

ALTER TABLE core.company ADD COLUMN website TEXT;

ALTER TABLE core.company ADD CONSTRAINT ck_company_address_line1_length CHECK (char_length(address_line1) <= 200);

ALTER TABLE core.company ADD CONSTRAINT ck_company_address_line2_length CHECK (char_length(address_line2) <= 200);

ALTER TABLE core.company ADD CONSTRAINT ck_company_city_length CHECK (char_length(city) <= 100);

ALTER TABLE core.company ADD CONSTRAINT ck_company_email_length CHECK (char_length(email) <= 320);

ALTER TABLE core.company ADD CONSTRAINT ck_company_phone_length CHECK (char_length(phone) <= 50);

ALTER TABLE core.company ADD CONSTRAINT ck_company_postal_code_length CHECK (char_length(postal_code) <= 20);

ALTER TABLE core.company ADD CONSTRAINT ck_company_registration_number_length CHECK (char_length(registration_number) <= 50);

ALTER TABLE core.company ADD CONSTRAINT ck_company_tax_id_length CHECK (char_length(tax_id) <= 50);

ALTER TABLE core.company ADD CONSTRAINT ck_company_vat_id_length CHECK (char_length(vat_id) <= 50);

ALTER TABLE core.company ADD CONSTRAINT ck_company_website_length CHECK (char_length(website) <= 200);
