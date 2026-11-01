-- CRM sales pipeline (issue #47): Contact, Address, Lead, Opportunity,
-- and the promoted Customer columns.
-- Forward-only: created through core.create_entity_table so standard
-- columns, indexes, RLS, grants and the audit trigger stay consistent.

-- Promote the POC Customer: company/person kind, tax id, website,
-- industry, tags. Existing rows read as companies via the default.
alter table crm.customer
  add column kind text not null default 'Company'
    constraint ck_customer_kind check (kind in ('Company', 'Person')),
  add column tax_id text,
  add column website text,
  add column industry text,
  add column tags text;

-- Contact: a person linked to one Customer. At most one primary contact
-- per customer: the partial index below rejects a second primary (409
-- through the single write path); soft-deleted rows stay out.
select core.create_entity_table('crm', 'contact', false);

alter table crm.contact
  add column contact_name text not null,
  add column customer uuid not null,
  add column role text,
  add column email text,
  add column phone text,
  add column is_primary boolean not null default false,
  add column notes text;

create unique index if not exists uq_contact_primary_per_customer
  on crm.contact (tenant_id, customer)
  where is_primary and deleted_at is null;

-- Address: linked to a Customer or a Contact (at least one; the check
-- below maps to a 400). `country_code` is a plain ISO code text field:
-- the optional masterdata module may upgrade it to a Country link later
-- through a `uses` of `masterdata.country` without touching this table.
select core.create_entity_table('crm', 'address', false);

alter table crm.address
  add column customer uuid,
  add column contact uuid,
  add column kind text not null default 'Billing'
    constraint ck_address_kind check (kind in ('Billing', 'Shipping', 'Other')),
  add column address_line1 text not null,
  add column address_line2 text,
  add column city text,
  add column postal_code text,
  add column country_code text,
  add constraint ck_address_target
    check (customer is not null or contact is not null);

-- Lead: unqualified business. `converted_*` links are stamped by
-- `POST /api/v1/m/crm/leads/{id}/convert` and gate the 409 on reconversion.
select core.create_entity_table('crm', 'lead', false);

alter table crm.lead
  add column lead_name text not null,
  add column company text,
  add column email text,
  add column phone text,
  add column source text,
  add column status text not null default 'New'
    constraint ck_lead_status check (status in ('New', 'Contacted', 'Qualified', 'Lost')),
  add column notes text,
  add column converted_customer uuid,
  add column converted_contact uuid,
  add column converted_opportunity uuid;

-- Opportunity: qualified deal with a Customer. The amount is numeric, the
-- currency a plain 3-letter code; probability is a 0-100 percent.
select core.create_entity_table('crm', 'opportunity', false);

alter table crm.opportunity
  add column opportunity_name text not null,
  add column customer uuid not null,
  add column stage text not null default 'New'
    constraint ck_opportunity_stage
    check (stage in ('New', 'Qualified', 'Proposal', 'Negotiation', 'Won', 'Lost')),
  add column expected_value numeric,
  add column currency_code text,
  add column expected_close_date date,
  add column probability numeric
    constraint ck_opportunity_probability
    check (probability is null or (probability >= 0 and probability <= 100)),
  add column notes text;
