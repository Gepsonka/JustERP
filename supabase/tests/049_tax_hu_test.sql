-- pgTAP: tax engine and Hungary pack storage (issue #63, §6.4, §20, §22).
--
-- The kernel TaxSettings singleton, the invoicing tax child tables and the
-- optional tax_hu rate/category/settings tables: RLS is forced, client
-- roles hold no grants, validity/money checks hold at the database level,
-- a nullable line tax_rate keeps the provider/category default, and the
-- engine role cannot read or write another tenant. Real tables are used
-- and the file ends with a rollback.
begin;
select plan(29);

select has_schema('tax_hu', 'tax_hu schema exists');
select has_table('tax_hu', 'tax_category', 'tax category table exists');
select has_table('tax_hu', 'tax_rate', 'tax rate table exists');
select has_table('tax_hu', 'tax_settings', 'tax settings table exists');
select has_table('core', 'tax_settings', 'kernel tax settings table exists');

select ok(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where (n.nspname, c.relname) in (
      ('tax_hu', 'tax_category'), ('tax_hu', 'tax_rate'), ('tax_hu', 'tax_settings'),
      ('invoicing', 'sales_invoice_tax'), ('invoicing', 'purchase_invoice_tax'))
      and c.relrowsecurity and c.relforcerowsecurity) = 5,
  'RLS is enabled and forced on every tax table');

select table_privs_are('tax_hu', 'tax_category', 'anon', array[]::text[],
  'anon has no privileges on tax categories');
select table_privs_are('tax_hu', 'tax_rate', 'authenticated', array[]::text[],
  'authenticated has no privileges on tax rates');
select table_privs_are('tax_hu', 'tax_settings', 'authenticated', array[]::text[],
  'authenticated has no privileges on tax settings');
select table_privs_are('invoicing', 'sales_invoice_tax', 'authenticated', array[]::text[],
  'authenticated has no privileges on invoice tax rows');

select has_index('core', 'tax_settings', 'ux_tax_settings_singleton_tenant',
  'kernel tax settings are one row per tenant');
select has_index('tax_hu', 'tax_category', 'ux_tax_hu_category_code',
  'tax category codes are unique per tenant');
select has_index('tax_hu', 'tax_rate', 'ux_tax_hu_rate_code_from',
  'tax rate codes are unique per start date');

select has_column('invoicing', 'sales_invoice', 'tax_number',
  'sales invoice carries the party tax number');
select has_column('invoicing', 'purchase_invoice', 'tax_status',
  'purchase invoice carries the party tax status');
select has_column('invoicing', 'sales_invoice_line', 'tax_category',
  'sales invoice line carries a tax category');
select has_column('invoicing', 'sales_invoice_tax', 'tax_amount',
  'sales invoice tax rows carry the amount');
select has_function('tax_hu', 'is_finite_amount', '{numeric}',
  'tax pack money finiteness predicate exists');
select has_trigger('tax_hu', 'tax_category', 'audit_change',
  'tax categories are audited');
select has_trigger('invoicing', 'sales_invoice_tax', 'child_lifecycle_immutable',
  'invoice tax rows freeze with their parent');

-- A draft parent for the child checks, and a foreign tenant's category
-- for the isolation checks.
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date)
  values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0',
    '11111111-1111-1111-1111-111111111111', 'SINV-49-CHECK', 'ACME', '2026-02-10');
insert into tax_hu.tax_category
  (id, tenant_id, name, code, treatment)
  values ('44444444-4444-4444-4444-444444444444',
    '22222222-2222-2222-2222-222222222222', 'CAT-49-OTHER', 'other', 'vat');

-- Validity and money checks hold whatever writes the rows.
select throws_ok(
  $$insert into tax_hu.tax_category
     (tenant_id, name, code, treatment)
     values ('11111111-1111-1111-1111-111111111111', 'CAT-49-BAD', 'bad', 'sideways')$$,
  '23514'::char(5), null::text, 'unknown category treatment refused');
select throws_ok(
  $$insert into tax_hu.tax_rate
     (tenant_id, name, code, category, rate, valid_from)
     values ('11111111-1111-1111-1111-111111111111', 'RATE-49-BAD', 'HU-49',
       '33333333-3333-3333-3333-333333333333', 101, '2026-01-01')$$,
  '23514'::char(5), null::text, 'rate above 100 refused');
select throws_ok(
  $$insert into tax_hu.tax_rate
     (tenant_id, name, code, category, rate, valid_from, valid_to)
     values ('11111111-1111-1111-1111-111111111111', 'RATE-49-DATE', 'HU-49D',
       '33333333-3333-3333-3333-333333333333', 27, '2026-02-01', '2026-01-01')$$,
  '23514'::char(5), null::text, 'rate validity cannot run backwards');
select throws_ok(
  $$insert into invoicing.sales_invoice_tax
     (tenant_id, parent_id, parent_field, idx, tax_code, tax_amount)
     values ('11111111-1111-1111-1111-111111111111',
       'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0', 'tax_breakdown', 0, 'HU-27', -1)$$,
  '23514'::char(5), null::text, 'negative tax amount refused');
select lives_ok(
  $$insert into invoicing.sales_invoice_line
     (tenant_id, name, parent_id, parent_field, idx, item, qty, rate)
     values ('11111111-1111-1111-1111-111111111111', 'L-49-NULLRATE',
       'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0', 'lines', 0, 'Widget', 1, 10)$$,
  'a line may omit tax_rate so the provider/category decides');
select throws_ok(
  $$insert into invoicing.purchase_invoice
     (tenant_id, name, supplier, posting_date, tax_status)
     values ('11111111-1111-1111-1111-111111111111', 'PINV-49-BAD',
       'ACME', '2026-02-10', 'Bogus')$$,
  '23514'::char(5), null::text, 'unknown party tax status refused');

grant usage on schema extensions to erp_engine;
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);
select set_config('app.user_id', '11111111-1111-1111-1111-111111111111', true);

select is_empty(
  $$select 1 from tax_hu.tax_category
     where tenant_id = '22222222-2222-2222-2222-222222222222'$$,
  'engine scoped to tenant A cannot read tenant B tax categories');
select throws_ok(
  $$insert into tax_hu.tax_rate
     (tenant_id, name, code, category, rate, valid_from)
     values ('22222222-2222-2222-2222-222222222222', 'RATE-49-HIJACK', 'HU-49H',
       '44444444-4444-4444-4444-444444444444', 27, '2026-01-01')$$,
  '42501'::char(5), null::text, 'engine scoped to tenant A cannot insert tenant B rates');
select lives_ok(
  $$insert into tax_hu.tax_category
     (id, tenant_id, name, code, treatment)
     values ('55555555-5555-5555-5555-555555555555',
       '11111111-1111-1111-1111-111111111111', 'CAT-49-OWN', 'own', 'vat')$$,
  'engine scoped to tenant A inserts its own category');

select * from finish();
rollback;
