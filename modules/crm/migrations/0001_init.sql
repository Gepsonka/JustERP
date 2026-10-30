-- CRM POC: Customer entity table (ARCHITECTURE.md §6.2, §6.3; issue #8).
-- Forward-only: created through core.create_entity_table so standard
-- columns, indexes, RLS, grants and the audit trigger stay consistent.
create schema if not exists crm;

select core.create_entity_table('crm', 'customer', false);

alter table crm.customer
  add column customer_name text not null,
  add column email text,
  add column phone text,
  add column status text not null default 'Lead'
    constraint ck_customer_status check (status in ('Lead', 'Active', 'Inactive')),
  add column notes text;

-- Email lookup per tenant; soft-deleted rows and NULL emails stay out so
-- re-adding a removed address never conflicts.
create unique index if not exists uq_customer_tenant_id_email
  on crm.customer (tenant_id, lower(email))
  where email is not null and deleted_at is null;
