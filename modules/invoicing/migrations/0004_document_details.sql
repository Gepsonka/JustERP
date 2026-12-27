-- invoicing: document details
--
-- Generated from modules/invoicing/metadata by `erp db revision invoicing`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE invoicing.purchase_invoice ADD COLUMN delivery_date DATE;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN party_address_line1 TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN party_address_line2 TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN party_postal_code TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN party_city TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN party_address_country TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN base_tax_total NUMERIC;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_id UUID;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_name TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_address_line1 TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_address_line2 TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_postal_code TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_city TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_country TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_tax_id TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_vat_id TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_registration_number TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_email TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_phone TEXT;

ALTER TABLE invoicing.purchase_invoice ADD COLUMN company_website TEXT;

ALTER TABLE invoicing.purchase_invoice_line ADD COLUMN uom TEXT;

ALTER TABLE invoicing.purchase_invoice_tax ADD COLUMN base_tax_amount NUMERIC;

ALTER TABLE invoicing.sales_invoice ADD COLUMN delivery_date DATE;

ALTER TABLE invoicing.sales_invoice ADD COLUMN party_address_line1 TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN party_address_line2 TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN party_postal_code TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN party_city TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN party_address_country TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN base_tax_total NUMERIC;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_id UUID;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_name TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_address_line1 TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_address_line2 TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_postal_code TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_city TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_country TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_tax_id TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_vat_id TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_registration_number TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_email TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_phone TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_website TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_bank_name TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_bank_account_number TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_bank_iban TEXT;

ALTER TABLE invoicing.sales_invoice ADD COLUMN company_bank_bic TEXT;

ALTER TABLE invoicing.sales_invoice_line ADD COLUMN uom TEXT;

ALTER TABLE invoicing.sales_invoice_tax ADD COLUMN base_tax_amount NUMERIC;

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT ck_purchase_invoice_base_tax_total CHECK (base_tax_total >= 0 AND base_tax_total < 10000000000000000);

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT ck_purchase_invoice_base_tax_total_finite CHECK (base_tax_total > '-Infinity' AND base_tax_total < 'Infinity');

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT ck_purchase_invoice_party_address_country_length CHECK (char_length(party_address_country) <= 100);

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT ck_purchase_invoice_party_address_line1_length CHECK (char_length(party_address_line1) <= 200);

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT ck_purchase_invoice_party_address_line2_length CHECK (char_length(party_address_line2) <= 200);

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT ck_purchase_invoice_party_city_length CHECK (char_length(party_city) <= 100);

ALTER TABLE invoicing.purchase_invoice ADD CONSTRAINT ck_purchase_invoice_party_postal_code_length CHECK (char_length(party_postal_code) <= 20);

ALTER TABLE invoicing.purchase_invoice_line ADD CONSTRAINT ck_purchase_invoice_line_uom_length CHECK (char_length(uom) <= 50);

ALTER TABLE invoicing.purchase_invoice_tax ADD CONSTRAINT ck_purchase_invoice_tax_base_amount CHECK (base_tax_amount >= 0 AND base_tax_amount < 10000000000000000);

ALTER TABLE invoicing.purchase_invoice_tax ADD CONSTRAINT ck_purchase_invoice_tax_base_tax_amount_finite CHECK (base_tax_amount > '-Infinity' AND base_tax_amount < 'Infinity');

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_base_tax_total CHECK (base_tax_total >= 0 AND base_tax_total < 10000000000000000);

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_base_tax_total_finite CHECK (base_tax_total > '-Infinity' AND base_tax_total < 'Infinity');

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_party_address_country_length CHECK (char_length(party_address_country) <= 100);

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_party_address_line1_length CHECK (char_length(party_address_line1) <= 200);

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_party_address_line2_length CHECK (char_length(party_address_line2) <= 200);

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_party_city_length CHECK (char_length(party_city) <= 100);

ALTER TABLE invoicing.sales_invoice ADD CONSTRAINT ck_sales_invoice_party_postal_code_length CHECK (char_length(party_postal_code) <= 20);

ALTER TABLE invoicing.sales_invoice_line ADD CONSTRAINT ck_sales_invoice_line_uom_length CHECK (char_length(uom) <= 50);

ALTER TABLE invoicing.sales_invoice_tax ADD CONSTRAINT ck_sales_invoice_tax_base_amount CHECK (base_tax_amount >= 0 AND base_tax_amount < 10000000000000000);

ALTER TABLE invoicing.sales_invoice_tax ADD CONSTRAINT ck_sales_invoice_tax_base_tax_amount_finite CHECK (base_tax_amount > '-Infinity' AND base_tax_amount < 'Infinity');
