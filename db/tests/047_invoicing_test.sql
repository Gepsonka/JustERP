-- pgTAP: Invoicing module tables (issue #60, ARCHITECTURE.md §6.4, §20, §22).
--
-- Sales Invoice and Purchase Invoice (+ child lines) and the Invoice
-- Settings singleton: no RLS, tenant isolation holds
-- through the engine, client roles hold no grants on business
-- tables (child rows freeze with their parent through a kernel write
-- hook, #358), and the database checks
-- hold the money/date/status rules whatever code writes the rows. The
-- ledger itself (balanced vouchers) is asserted in 045; this file proves
-- the invoice storage and guards. Real invoice tables are used and the
-- file ends with a rollback, so nothing persists.
begin;
select plan(36);

select has_schema('invoicing', 'invoicing schema exists');
select has_table('invoicing', 'sales_invoice', 'sales invoice table exists');
select has_table('invoicing', 'sales_invoice_line', 'sales invoice line table exists');
select has_table('invoicing', 'purchase_invoice', 'purchase invoice table exists');
select has_table('invoicing', 'purchase_invoice_line', 'purchase invoice line table exists');
select has_table('invoicing', 'invoice_settings', 'invoice settings table exists');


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

-- Multi-currency and tax columns.
select has_column('invoicing', 'sales_invoice', 'tax_account',
  'sales invoice carries a tax account');
select has_column('invoicing', 'sales_invoice', 'exchange_rate',
  'sales invoice carries the posting rate');
select has_column('invoicing', 'purchase_invoice', 'base_currency',
  'purchase invoice records the base currency');
select has_column('invoicing', 'sales_invoice_line', 'tax_rate',
  'sales invoice lines carry a tax rate');

-- Lifecycle wiring (the audit trail is the engine's write hook, #357).
select hasnt_trigger('invoicing', 'sales_invoice', 'lifecycle_immutable',
  'no lifecycle trigger on sales invoices: a kernel write hook (#358)');
select hasnt_trigger('invoicing', 'sales_invoice_line', 'child_lifecycle_immutable',
  'no child lifecycle trigger on sales invoice lines: a kernel write hook (#358)');
select hasnt_trigger('invoicing', 'purchase_invoice', 'lifecycle_immutable',
  'no lifecycle trigger on purchase invoices: a kernel write hook (#358)');
select hasnt_trigger('invoicing', 'purchase_invoice_line', 'child_lifecycle_immutable',
  'no child lifecycle trigger on purchase invoice lines: a kernel write hook (#358)');

-- Business checks hold at the database level, on rows of a draft parent.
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
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, grand_total)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-NAN',
       'ACME', '2026-02-10', 'NaN')$$,
  '23514'::char(5), null::text, 'NaN is not a money value');
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, grand_total)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-INF',
       'ACME', '2026-02-10', 'Infinity')$$,
  '23514'::char(5), null::text, 'Infinity is not a money value');

select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, exchange_rate)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-RATENAN',
       'ACME', '2026-02-10', 'NaN')$$,
  '23514'::char(5), null::text, 'NaN is not an exchange rate');
select throws_ok(
  $$insert into invoicing.purchase_invoice
     (tenant_id, name, supplier, posting_date, exchange_rate)
     values ('11111111-1111-1111-1111-111111111111', 'PINV-47-RATEINF',
       'ACME', '2026-02-10', 'Infinity')$$,
  '23514'::char(5), null::text, 'Infinity is not an exchange rate');

-- The account links are foreign keys to the accounting module (#365).
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, tax_account)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-ACCOUNT',
       'ACME', '2026-02-10', 'dddddddd-dddd-dddd-dddd-dddddddddddd')$$,
  '23503'::char(5), null::text, 'an unknown tax account is refused');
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

-- Like the API path.
select set_config('app.user_id', '11111111-1111-1111-1111-111111111111', true);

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

-- A submitted document freezes its fields and its child rows.
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1',
    '11111111-1111-1111-1111-111111111111', 'SINV-47-SUB', 'ACME',
    '2026-02-10', 1,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

create role erp_pgtap_t47 nologin; -- rolled back with the test
grant usage on schema extensions to erp_pgtap_t47; -- pgTAP functions
set local role erp_pgtap_t47;
select throws_ok(
  $$insert into invoicing.sales_invoice
     (tenant_id, name, customer, posting_date, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SINV-47-CLIENT',
       'ACME', '2026-02-10',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '42501'::char(5), null::text, 'a role without business grants cannot write business tables');

select * from finish();
rollback;
