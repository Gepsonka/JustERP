-- pgTAP: Invoicing module tables (issue #60, ARCHITECTURE.md §6.4, §20, §22).
--
-- Sales Invoice and Purchase Invoice (+ child lines) and the Invoice
-- Settings singleton: RLS is enabled and forced, tenant isolation holds
-- through the engine role, client roles hold no grants on business
-- tables, child rows freeze with their parent, and the database checks
-- hold the money/date/status rules whatever code writes the rows. The
-- ledger itself (balanced vouchers) is asserted in 045; this file proves
-- the invoice storage and guards. Real invoice tables are used and the
-- file ends with a rollback, so nothing persists.
begin;
select plan(46);

select has_schema('invoicing', 'invoicing schema exists');
select has_table('invoicing', 'sales_invoice', 'sales invoice table exists');
select has_table('invoicing', 'sales_invoice_line', 'sales invoice line table exists');
select has_table('invoicing', 'purchase_invoice', 'purchase invoice table exists');
select has_table('invoicing', 'purchase_invoice_line', 'purchase invoice line table exists');
select has_table('invoicing', 'invoice_settings', 'invoice settings table exists');

select ok(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'invoicing' and c.relname in
      ('sales_invoice', 'sales_invoice_line', 'purchase_invoice',
       'purchase_invoice_line', 'invoice_settings')
      and c.relrowsecurity and c.relforcerowsecurity) = 5,
  'RLS is enabled and forced on every invoicing table');

select ok(not has_table_privilege('public', 'invoicing.sales_invoice',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on sales invoices');
select ok(not has_table_privilege('public', 'invoicing.invoice_settings',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on invoice settings');
select ok(not has_table_privilege('public', 'invoicing.sales_invoice_line',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on sales invoice lines');
select ok(not has_table_privilege('public', 'invoicing.purchase_invoice',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on purchase invoices');

-- Singleton + lookup indexes.
select has_index('invoicing', 'invoice_settings', 'ux_invoice_settings_singleton_tenant',
  'invoice settings are one row per tenant');
select has_index('invoicing', 'sales_invoice', 'ix_sales_invoice_sales_order',
  'sales invoices index their source order');
select has_index('invoicing', 'purchase_invoice', 'ix_purchase_invoice_purchase_receipt',
  'purchase invoices index their source receipt');
select has_index('invoicing', 'sales_invoice_line', 'ix_sales_invoice_line_order_line',
  'sales invoice lines index their source order line');

-- Multi-currency and tax columns and the shared finiteness predicate.
select has_column('invoicing', 'sales_invoice', 'tax_account',
  'sales invoice carries a tax account');
select has_column('invoicing', 'sales_invoice', 'exchange_rate',
  'sales invoice carries the posting rate');
select has_column('invoicing', 'purchase_invoice', 'base_currency',
  'purchase invoice records the base currency');
select has_column('invoicing', 'sales_invoice_line', 'tax_rate',
  'sales invoice lines carry a tax rate');
select has_function('invoicing', 'is_finite_amount', '{numeric}',
  'money finiteness predicate exists');
select ok(
  not has_function_privilege('public', 'invoicing.is_finite_amount(numeric)', 'execute'),
  'public cannot execute the money predicate');

-- Lifecycle and audit wiring.
select has_trigger('invoicing', 'sales_invoice', 'lifecycle_immutable',
  'sales invoices carry the lifecycle trigger');
select has_trigger('invoicing', 'sales_invoice_line', 'child_lifecycle_immutable',
  'sales invoice lines carry the child lifecycle trigger');
select has_trigger('invoicing', 'purchase_invoice', 'audit_change',
  'purchase invoices are audited');
select has_trigger('invoicing', 'purchase_invoice', 'lifecycle_immutable',
  'purchase invoices carry the lifecycle trigger');
select has_trigger('invoicing', 'purchase_invoice_line', 'child_lifecycle_immutable',
  'purchase invoice lines carry the child lifecycle trigger');

-- Business checks hold at the database level. Child checks need a draft
-- parent: the child lifecycle guard resolves it before the CHECKs run.
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
  values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0',
    '11111111-1111-1111-1111-111111111111', 'SINV-47-CHECK', 'ACME',
    '2026-02-10',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, status, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-BADSTATUS',
       'ACME', '2026-02-10', 'Bogus',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'unknown invoice status refused');
select throws_ok(
  $$insert into invoicing.sales_invoice_line
     (tenant_id, name, parent_id, parent_field, idx, item, qty, rate,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'L-47-ZERO',
       'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0', 'lines', 0, 'Widget', 0, 10,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'zero invoice quantity refused');
select throws_ok(
  $$insert into invoicing.sales_invoice_line
     (tenant_id, name, parent_id, parent_field, idx, item, qty, rate, tax_rate,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'L-47-TAX',
       'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c0', 'lines', 0, 'Widget', 1, 10, 101,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'tax rate above 100 refused');
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, exchange_rate,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-RATE',
       'ACME', '2026-02-10', 0,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'zero exchange rate refused');
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, due_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-DUE',
       'ACME', '2026-02-10', '2026-02-01',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'due date before the posting date refused');
select ok(
  invoicing.is_finite_amount('NaN'::numeric) = false,
  'NaN is not a finite money value');
select throws_ok(
  $$insert into invoicing.purchase_invoice
     (tenant_id, name, supplier, posting_date, status, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'PINV-47-BAD',
       'ACME', '2026-02-10', 'Bogus',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'unknown purchase invoice status refused');
select throws_ok(
  $$insert into invoicing.purchase_invoice
     (tenant_id, name, supplier, posting_date, due_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'PINV-47-DUE',
       'ACME', '2026-02-10', '2026-02-01',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'purchase due date before posting refused');

-- A purchase invoice (lifecycle/audit coverage) and a draft parent with a
-- child that becomes submitted, for the child freeze checks.
insert into invoicing.purchase_invoice
  (id, tenant_id, name, supplier, posting_date, docstatus, owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0c1',
    '11111111-1111-1111-1111-111111111111', 'PINV-47-SUB', 'ACME',
    '2026-02-10', 1,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0d1',
    '11111111-1111-1111-1111-111111111111', 'SINV-47-CHILD', 'ACME',
    '2026-02-10',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into invoicing.sales_invoice_line
  (id, tenant_id, name, parent_id, parent_field, idx, item, qty, rate,
   owner_id, created_by, modified_by)
  values ('d0d0d0d0-d0d0-d0d0-d0d0-d0d0d0d0d0d1',
    '11111111-1111-1111-1111-111111111111', 'L-47-CHILD',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0d1', 'lines', 0, 'Widget', 1, 10,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
update invoicing.sales_invoice set docstatus = 1
 where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0d1';

-- Seed a foreign tenant's invoice as the privileged role.
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
  values ('b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b1',
    '22222222-2222-2222-2222-222222222222', 'SINV-47-OTHER', 'Other Co',
    '2026-02-10',
    '22222222-2222-2222-2222-222222222222',
    '22222222-2222-2222-2222-222222222222',
    '22222222-2222-2222-2222-222222222222');

-- Tenant isolation through the engine role, like the API uses.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);
select set_config('app.user_id', '11111111-1111-1111-1111-111111111111', true);

select is_empty(
  $$select 1 from invoicing.sales_invoice
     where tenant_id = '22222222-2222-2222-2222-222222222222'$$,
  'engine scoped to tenant A cannot read tenant B invoices');
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
     values ('22222222-2222-2222-2222-222222222222', 'SINV-47-HIJACK',
       'Other Co', '2026-02-10',
       '22222222-2222-2222-2222-222222222222',
       '22222222-2222-2222-2222-222222222222',
       '22222222-2222-2222-2222-222222222222')$$,
  '42501'::char(5), null::text, 'engine scoped to tenant A cannot insert tenant B rows');
select lives_ok(
  $$insert into invoicing.sales_invoice
     (id, tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
     values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0a0',
       '11111111-1111-1111-1111-111111111111', 'SINV-47-OWN', 'ACME',
       '2026-02-10',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'engine scoped to tenant A inserts its own draft');

reset role;
-- A submitted document freezes its fields and its child rows.
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1',
    '11111111-1111-1111-1111-111111111111', 'SINV-47-SUB', 'ACME',
    '2026-02-10', 1,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);

select throws_ok(
  $$update invoicing.sales_invoice set customer = 'Changed'
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1'$$,
  'P0001'::char(5), null::text, 'submitted invoice fields are frozen');
select throws_ok(
  $$insert into invoicing.sales_invoice_line
     (tenant_id, name, parent_id, parent_field, idx, item, qty, rate,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'L-47-SUB',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', 'lines', 0, 'Widget', 1, 10,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'child rows of a submitted invoice are frozen');

select throws_ok(
  $$update invoicing.sales_invoice_line set qty = 2
     where id = 'd0d0d0d0-d0d0-d0d0-d0d0-d0d0d0d0d0d1'$$,
  'P0001'::char(5), null::text, 'child rows of a submitted invoice cannot be updated');
select throws_ok(
  $$delete from invoicing.sales_invoice_line
     where id = 'd0d0d0d0-d0d0-d0d0-d0d0-d0d0d0d0d0d1'$$,
  'P0001'::char(5), null::text, 'child rows of a submitted invoice cannot be deleted');
select throws_ok(
  $$delete from invoicing.sales_invoice
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0d1'$$,
  'P0001'::char(5), null::text, 'a submitted invoice cannot be deleted');
select throws_ok(
  $$update invoicing.purchase_invoice set supplier = 'Changed'
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0c1'$$,
  'P0001'::char(5), null::text, 'submitted purchase invoice fields are frozen');
select ok(
  exists (select 1 from audit.change_log
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and entity = 'invoicing.sales_invoice'),
  'sales invoice writes are audited');
select ok(
  exists (select 1 from audit.change_log
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and entity = 'invoicing.purchase_invoice'),
  'purchase invoice writes are audited');

reset role;
grant usage on schema extensions to erp_auth; -- pgTAP functions; rolled back with the test
set local role erp_auth;
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-CLIENT',
       'ACME', '2026-02-10',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '42501'::char(5), null::text, 'a role without business grants (erp_auth) cannot write business tables');

select * from finish();
rollback;
