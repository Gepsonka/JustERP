-- pgTAP: tax engine and Hungary pack storage (issue #63, §6.4, §20, §22).
--
-- The kernel TaxSettings singleton, the invoicing tax child tables and the
-- optional tax_hu rate/category/settings tables: RLS is forced, client
-- roles hold no grants, validity/money checks hold at the database level,
-- a nullable line tax_rate keeps the provider/category default, and the
-- engine role cannot read or write another tenant. Real tables are used
-- and the file ends with a rollback.
begin;
select plan(48);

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

select ok(not has_table_privilege('public', 'tax_hu.tax_category',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on tax categories');
select ok(not has_table_privilege('public', 'tax_hu.tax_rate',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on tax rates');
select ok(not has_table_privilege('public', 'tax_hu.tax_settings',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on tax settings');
select ok(not has_table_privilege('public', 'invoicing.sales_invoice_tax',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on invoice tax rows');

select ok(not has_table_privilege('public', 'core.tax_settings',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on kernel tax settings');
select ok(
  (select relrowsecurity and relforcerowsecurity from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'core' and c.relname = 'tax_settings'),
  'RLS is enabled and forced on kernel tax settings');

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

insert into tax_hu.tax_category
  (id, tenant_id, name, code, treatment)
  values ('33333333-3333-3333-3333-333333333333',
    '11111111-1111-1111-1111-111111111111', 'CAT-49-BASE', 'standard', 'vat');
insert into tax_hu.tax_rate
  (tenant_id, name, code, category, rate, valid_from)
  values ('11111111-1111-1111-1111-111111111111', 'RATE-49-BASE', 'HU-49D',
    '33333333-3333-3333-3333-333333333333', 27, '2026-01-01');
insert into core.tax_settings (tenant_id, name, provider)
  values ('11111111-1111-1111-1111-111111111111', 'TAXSET-49-OWN', 'simple')
  on conflict (tenant_id) do nothing;
insert into invoicing.purchase_invoice
  (id, tenant_id, name, supplier, posting_date, owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0c1',
    '11111111-1111-1111-1111-111111111111', 'PINV-49-BASE', 'ACME',
    '2026-02-10',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into invoicing.purchase_invoice
  (id, tenant_id, name, supplier, posting_date, owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0c2',
    '11111111-1111-1111-1111-111111111111', 'PINV-49-TAXSTATUS', 'ACME',
    '2026-02-10',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

select throws_ok(
  $$insert into tax_hu.tax_category
     (tenant_id, name, code, treatment)
     values ('11111111-1111-1111-1111-111111111111', 'CAT-49-DUP', 'standard', 'vat')$$,
  '23505'::char(5), null::text, 'duplicate category code refused');
select throws_ok(
  $$insert into tax_hu.tax_rate
     (tenant_id, name, code, category, rate, valid_from)
     values ('11111111-1111-1111-1111-111111111111', 'RATE-49-DUP', 'HU-49D',
       '33333333-3333-3333-3333-333333333333', 27, '2026-01-01')$$,
  '23505'::char(5), null::text, 'duplicate rate code/start date refused');
select throws_ok(
  $$insert into core.tax_settings (tenant_id, name, provider)
     values ('11111111-1111-1111-1111-111111111111', 'TAXSET-49-DUP', 'simple')$$,
  '23505'::char(5), null::text, 'kernel tax settings are a singleton');
select throws_ok(
  $$insert into tax_hu.tax_rate
     (tenant_id, name, code, category, rate, valid_from)
     values ('11111111-1111-1111-1111-111111111111', 'RATE-49-NEG', 'HU-49N',
       '33333333-3333-3333-3333-333333333333', -1, '2026-01-01')$$,
  '23514'::char(5), null::text, 'negative rate refused');
select throws_ok(
  $$insert into tax_hu.tax_rate
     (tenant_id, name, code, category, rate, valid_from)
     values ('11111111-1111-1111-1111-111111111111', 'RATE-49-NAN', 'HU-49X',
       '33333333-3333-3333-3333-333333333333', 'NaN', '2026-01-01')$$,
  '23514'::char(5), null::text, 'NaN rate refused');
select throws_ok(
  $$insert into invoicing.sales_invoice_tax
     (tenant_id, parent_id, parent_field, idx, tax_code, taxable_base, tax_amount)
     values ('11111111-1111-1111-1111-111111111111',
       'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0', 'tax_breakdown', 1, 'HU-27', -1, 0)$$,
  '23514'::char(5), null::text, 'negative taxable base refused');
select throws_ok(
  $$insert into invoicing.sales_invoice_tax
     (tenant_id, parent_id, parent_field, idx, tax_code, rate, tax_amount)
     values ('11111111-1111-1111-1111-111111111111',
       'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0', 'tax_breakdown', 2, 'HU-27', 101, 0)$$,
  '23514'::char(5), null::text, 'invoice tax rate above 100 refused');
select throws_ok(
  $$insert into invoicing.purchase_invoice_tax
     (tenant_id, parent_id, parent_field, idx, tax_code, tax_amount)
     values ('11111111-1111-1111-1111-111111111111',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0c1', 'tax_breakdown', 0, 'HU-27', -1)$$,
  '23514'::char(5), null::text, 'negative purchase tax amount refused');
select throws_ok(
  $$update invoicing.sales_invoice
     set tax_status = 'Bogus'
     where id = 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0'$$,
  '23514'::char(5), null::text, 'unknown sales party tax status refused');
select throws_ok(
  $$update invoicing.purchase_invoice
     set tax_status = 'Bogus'
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0c2'$$,
  '23514'::char(5), null::text, 'unknown purchase party tax status refused');


insert into tax_hu.tax_rate
  (id, tenant_id, name, code, category, rate, valid_from)
  values ('66666666-6666-6666-6666-666666666666',
    '22222222-2222-2222-2222-222222222222', 'RATE-49-OTHER', 'HU-49-OTHER',
    '44444444-4444-4444-4444-444444444444', 27, '2026-01-01');
insert into tax_hu.tax_settings
  (id, tenant_id, name, default_category)
  values ('77777777-7777-7777-7777-777777777777',
    '22222222-2222-2222-2222-222222222222', 'TAXSET-49-OTHER', 'standard');
insert into core.tax_settings
  (id, tenant_id, name, provider)
  values ('88888888-8888-8888-8888-888888888888',
    '22222222-2222-2222-2222-222222222222', 'TAXSET-49-OTHER', 'simple');
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
  values ('b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b1',
    '22222222-2222-2222-2222-222222222222', 'SINV-49-OTHER', 'Other Co',
    '2026-02-10',
    '22222222-2222-2222-2222-222222222222',
    '22222222-2222-2222-2222-222222222222',
    '22222222-2222-2222-2222-222222222222');
insert into invoicing.sales_invoice_tax
  (id, tenant_id, parent_id, parent_field, idx, tax_code, tax_amount)
  values ('99999999-9999-9999-9999-999999999999',
    '22222222-2222-2222-2222-222222222222',
    'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b1', 'tax_breakdown', 0, 'HU-27', 27);
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, owner_id, created_by, modified_by)
  values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c1',
    '11111111-1111-1111-1111-111111111111', 'SINV-49-FROZEN', 'ACME',
    '2026-02-10', 0,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into invoicing.sales_invoice_tax
  (id, tenant_id, parent_id, parent_field, idx, tax_code, tax_amount)
  values ('c1c1c1c1-c1c1-c1c1-c1c1-c1c1c1c1c1c1',
    '11111111-1111-1111-1111-111111111111',
    'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c1', 'tax_breakdown', 0, 'HU-27', 27);
update invoicing.sales_invoice set docstatus = 1
 where id = 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c1';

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


select is_empty(
  $$select 1 from tax_hu.tax_rate
     where tenant_id = '22222222-2222-2222-2222-222222222222'$$,
  'engine scoped to tenant A cannot read tenant B tax rates');
select is_empty(
  $$select 1 from tax_hu.tax_settings
     where tenant_id = '22222222-2222-2222-2222-222222222222'$$,
  'engine scoped to tenant A cannot read tenant B tax settings');
select is_empty(
  $$select 1 from invoicing.sales_invoice_tax
     where tenant_id = '22222222-2222-2222-2222-222222222222'$$,
  'engine scoped to tenant A cannot read tenant B invoice tax rows');
select is_empty(
  $$select 1 from core.tax_settings
     where tenant_id = '22222222-2222-2222-2222-222222222222'$$,
  'engine scoped to tenant A cannot read tenant B kernel settings');
select throws_ok(
  $$insert into core.tax_settings (tenant_id, name, provider)
     values ('22222222-2222-2222-2222-222222222222', 'TAXSET-49-HIJACK', 'simple')$$,
  '42501'::char(5), null::text, 'engine scoped to tenant A cannot insert tenant B settings');
select throws_ok(
  $$insert into invoicing.sales_invoice_tax
     (tenant_id, parent_id, parent_field, idx, tax_code, tax_amount)
     values ('11111111-1111-1111-1111-111111111111',
       'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c1', 'tax_breakdown', 1, 'HU-27', 27)$$,
  'P0001'::char(5), null::text, 'tax rows of a submitted invoice are frozen');
select throws_ok(
  $$update invoicing.sales_invoice_tax set tax_amount = 1
     where id = 'c1c1c1c1-c1c1-c1c1-c1c1-c1c1c1c1c1c1'$$,
  'P0001'::char(5), null::text, 'submitted invoice tax rows cannot be updated');

select * from finish();
rollback;
