-- Invoice tax lines and party tax data (issue #63, ARCHITECTURE.md §20).
--
-- The tax engine (kernel `erp_core.tax`) returns a validated breakdown;
-- these child tables store one row per distinct tax code so the document
-- and the general-ledger posting use exactly the same numbers. Rows are
-- server-managed: the parent `tax_breakdown` table field is read-only, and
-- the module rewrites them only on a draft. A submitted invoice keeps its
-- stored tax rows forever (rate changes never rewrite history).
--
-- Forward-only: expand-only. The line `tax_rate` becomes nullable so an
-- omitted value means "use the tax category/provider rules" while an
-- explicit value (including 0) stays a per-line override. Existing rows
-- keep their 0/percentage values. No foreign keys: the tax account link is
-- validated by the engine against this tenant's chart.
set lock_timeout = '5s';

-- Party tax data stays plain data on the invoice: CRM, Sales, Purchasing
-- and the country pack are optional feature dependencies, never hard ones.
alter table invoicing.sales_invoice
  add column if not exists party_country text,
  add column if not exists tax_country text,
  add column if not exists tax_number text,
  add column if not exists tax_status text
    constraint ck_sales_invoice_tax_status
    check (tax_status is null or tax_status in ('Business', 'Consumer', 'Exempt'));

alter table invoicing.purchase_invoice
  add column if not exists party_country text,
  add column if not exists tax_country text,
  add column if not exists tax_number text,
  add column if not exists tax_status text
    constraint ck_purchase_invoice_tax_status
    check (tax_status is null or tax_status in ('Business', 'Consumer', 'Exempt'));

-- A blank line rate now means "provider/category decides"; an explicit
-- value is still an override. Existing values (including 0) stay as-is.
alter table invoicing.sales_invoice_line
  alter column tax_rate drop not null,
  alter column tax_rate drop default,
  add column if not exists tax_category text;

alter table invoicing.purchase_invoice_line
  alter column tax_rate drop not null,
  alter column tax_rate drop default,
  add column if not exists tax_category text;

-- Sales invoice tax rows: one row per distinct tax code/category/rate/
-- role/reverse-charge/exemption combination.
select core.create_entity_table('invoicing', 'sales_invoice_tax', true);

alter table invoicing.sales_invoice_tax
  add column tax_code text not null,
  add column tax_category text not null default 'standard',
  add column rate numeric not null default 0
    constraint ck_sales_invoice_tax_rate check (
      invoicing.is_finite_amount(rate) and rate >= 0 and rate <= 100),
  add column taxable_base numeric not null default 0
    constraint ck_sales_invoice_tax_base check (
      invoicing.is_finite_amount(taxable_base)
      and taxable_base >= 0 and taxable_base < 10000000000000000),
  add column tax_amount numeric not null default 0
    constraint ck_sales_invoice_tax_amount check (
      invoicing.is_finite_amount(tax_amount)
      and tax_amount >= 0 and tax_amount < 10000000000000000),
  add column tax_account uuid,
  add column reverse_charge boolean not null default false,
  add column exemption_reason text;

create index if not exists ix_sales_invoice_tax_code
  on invoicing.sales_invoice_tax (tenant_id, parent_id, tax_code);

-- Purchase invoice tax rows: the same shape; reverse-charge purchases use
-- the input account as the primary link and post the output side too.
select core.create_entity_table('invoicing', 'purchase_invoice_tax', true);

alter table invoicing.purchase_invoice_tax
  add column tax_code text not null,
  add column tax_category text not null default 'standard',
  add column rate numeric not null default 0
    constraint ck_purchase_invoice_tax_rate check (
      invoicing.is_finite_amount(rate) and rate >= 0 and rate <= 100),
  add column taxable_base numeric not null default 0
    constraint ck_purchase_invoice_tax_base check (
      invoicing.is_finite_amount(taxable_base)
      and taxable_base >= 0 and taxable_base < 10000000000000000),
  add column tax_amount numeric not null default 0
    constraint ck_purchase_invoice_tax_amount check (
      invoicing.is_finite_amount(tax_amount)
      and tax_amount >= 0 and tax_amount < 10000000000000000),
  add column tax_account uuid,
  add column reverse_charge boolean not null default false,
  add column exemption_reason text;

create index if not exists ix_purchase_invoice_tax_code
  on invoicing.purchase_invoice_tax (tenant_id, parent_id, tax_code);
