-- pgTAP: Payments module tables and guards (issue #61, ARCHITECTURE.md §6.4, §20, §22).
--
-- Payment Entry, its allocation child, the settings singleton and the
-- bank statement tables: RLS is enabled and forced, client roles hold no
-- grants, the database refuses over-allocation/foreign/cancelled
-- invoices and locks matched statement lines. Real tables are used and
-- the file ends with a rollback, so nothing persists.
begin;
select plan(40);

select has_schema('payments', 'payments schema exists');
select has_table('payments', 'payment_entry', 'payment entry table exists');
select has_table('payments', 'payment_allocation', 'payment allocation table exists');
select has_table('payments', 'payment_settings', 'payment settings table exists');
select has_table('payments', 'bank_account', 'bank account table exists');
select has_table('payments', 'bank_statement', 'bank statement table exists');
select has_table('payments', 'bank_statement_line', 'bank statement line table exists');

select ok(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'payments' and c.relname in
      ('payment_entry', 'payment_allocation', 'payment_settings',
       'bank_account', 'bank_statement', 'bank_statement_line')
      and c.relrowsecurity and c.relforcerowsecurity) = 6,
  'RLS is enabled and forced on every payments table');

select ok(not has_table_privilege('public', 'payments.payment_entry',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on payment entries');
select ok(not has_table_privilege('public', 'payments.bank_statement_line',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on statement lines');
select ok(not has_table_privilege('public', 'payments.payment_settings',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on payment settings');

select has_index('payments', 'payment_settings', 'ux_payment_settings_singleton_tenant',
  'payment settings are one row per tenant');
select has_index('payments', 'payment_allocation', 'uq_payment_allocation_invoice',
  'an invoice appears once per payment');
select has_index('payments', 'bank_statement', 'uq_bank_statement_source',
  'a statement file is imported once per bank account');
select has_index('payments', 'bank_statement_line', 'uq_bank_statement_line_fingerprint',
  'statement lines are fingerprinted');

select has_function('payments', 'is_finite_amount', '{numeric}',
  'money finiteness predicate exists');
select has_function('payments', 'check_payment_allocation', '{}',
  'allocation guard function exists');
select has_function('payments', 'lock_matched_statement_line', '{}',
  'matched line guard function exists');
select ok(
  not has_function_privilege('public', 'payments.is_finite_amount(numeric)', 'execute'),
  'public cannot execute the money predicate');

select has_trigger('payments', 'payment_entry', 'lifecycle_immutable',
  'payment entries carry the lifecycle trigger');
select has_trigger('payments', 'payment_allocation', 'child_lifecycle_immutable',
  'payment allocations carry the child lifecycle trigger');
select has_trigger('payments', 'payment_allocation', 'check_payment_allocation',
  'payment allocations carry the allocation guard');
select has_trigger('payments', 'bank_statement_line', 'lock_matched_statement_line',
  'statement lines carry the matched-line lock');
select has_trigger('payments', 'payment_entry', 'audit_change',
  'payment entries are audited');
select has_column('payments', 'payment_settings', 'exchange_gain_loss_account',
  'payment settings hold the realized FX account');
select has_column('payments', 'payment_allocation', 'invoice_base_amount',
  'allocations record the base amount settled at the invoice rate');

-- A large open invoice, a small open invoice, a cancelled invoice, an
-- EUR invoice, a real other-tenant invoice and one draft payment.
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, currency_code,
   grand_total, outstanding_amount, owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e001',
    '11111111-1111-1111-1111-111111111111', 'SINV-48-BIG', 'ACME',
    '2026-02-10', 1, 'USD', 1000, 1000,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, currency_code,
   grand_total, outstanding_amount, owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e004',
    '11111111-1111-1111-1111-111111111111', 'SINV-48-SMALL', 'ACME',
    '2026-02-10', 1, 'USD', 30, 30,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, currency_code,
   grand_total, outstanding_amount, owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e002',
    '11111111-1111-1111-1111-111111111111', 'SINV-48-CANCELLED', 'ACME',
    '2026-02-10', 2, 'USD', 100, 0,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, currency_code,
   grand_total, outstanding_amount, owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e003',
    '11111111-1111-1111-1111-111111111111', 'SINV-48-EUR', 'ACME',
    '2026-02-10', 1, 'EUR', 100, 100,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into invoicing.sales_invoice
  (id, tenant_id, name, customer, posting_date, docstatus, currency_code,
   grand_total, outstanding_amount, owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e005',
    '22222222-2222-2222-2222-222222222222', 'SINV-48-OTHER', 'OTHER',
    '2026-02-10', 1, 'USD', 100, 100,
    '22222222-2222-2222-2222-222222222222',
    '22222222-2222-2222-2222-222222222222',
    '22222222-2222-2222-2222-222222222222');

insert into payments.payment_entry
  (id, tenant_id, name, payment_type, party, posting_date, payment_account,
   amount, currency_code, owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101',
    '11111111-1111-1111-1111-111111111111', 'PAY-48-OPEN', 'Receive', 'ACME',
    '2026-02-15', 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e202', 100, 'USD',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

select throws_ok(
  $$insert into payments.payment_allocation
     (tenant_id, parent_id, parent_field, idx, invoice_type, invoice,
      allocated_amount, owner_id)
     values ('11111111-1111-1111-1111-111111111111',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e999', 'allocations', 0, 'Sales Invoice',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e001', 1,
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), '[user-facing] Payment allocation names an unknown payment',
  'an allocation under an unknown payment is refused');

select lives_ok(
  $$insert into payments.payment_allocation
     (tenant_id, name, parent_id, parent_field, idx, invoice_type, invoice,
      invoice_name, allocated_amount, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', null,
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101', 'allocations', 0, 'Sales Invoice',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e001', 'SINV-48-BIG', 40,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'a valid allocation is accepted');

-- Payment cap only: the invoice has 1000 open, the payment has 100, and
-- 40 is already allocated, so 70 exceeds the payment by 10.
select throws_ok(
  $$insert into payments.payment_allocation
     (tenant_id, parent_id, parent_field, idx, invoice_type, invoice,
      allocated_amount, owner_id)
     values ('11111111-1111-1111-1111-111111111111',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101', 'allocations', 1, 'Sales Invoice',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e001', 70,
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), '[user-facing] Payment allocation exceeds the payment amount',
  'allocations above the payment amount are refused');

-- Invoice cap only: 71 total is still under the payment's 100, but the
-- small invoice has only 30 open, so 31 exceeds its outstanding amount.
select throws_ok(
  $$insert into payments.payment_allocation
     (tenant_id, parent_id, parent_field, idx, invoice_type, invoice,
      allocated_amount, owner_id)
     values ('11111111-1111-1111-1111-111111111111',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101', 'allocations', 2, 'Sales Invoice',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e004', 31,
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), '[user-facing] Payment allocation exceeds the invoice outstanding amount',
  'allocations above the invoice outstanding are refused');

-- A real invoice owned by another tenant must read as unknown, not leak.
select throws_ok(
  $$insert into payments.payment_allocation
     (tenant_id, parent_id, parent_field, idx, invoice_type, invoice,
      allocated_amount, owner_id)
     values ('11111111-1111-1111-1111-111111111111',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101', 'allocations', 3, 'Sales Invoice',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e005', 1,
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), '[user-facing] Payment allocation names an unknown invoice',
  'another tenant invoice is refused');

select throws_ok(
  $$insert into payments.payment_allocation
     (tenant_id, parent_id, parent_field, idx, invoice_type, invoice,
      allocated_amount, owner_id)
     values ('11111111-1111-1111-1111-111111111111',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101', 'allocations', 4, 'Sales Invoice',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e002', 1,
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), '[user-facing] Payment allocation names an invoice that is not submitted',
  'a cancelled invoice cannot receive an allocation');

select throws_ok(
  $$insert into payments.payment_allocation
     (tenant_id, parent_id, parent_field, idx, invoice_type, invoice,
      allocated_amount, owner_id)
     values ('11111111-1111-1111-1111-111111111111',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101', 'allocations', 5, 'Sales Invoice',
       'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e003', 1,
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), '[user-facing] Payment allocation names an invoice in another currency',
  'an invoice in another currency is refused');

update payments.payment_entry set docstatus = 1
 where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101';
select throws_ok(
  $$update payments.payment_allocation set allocated_amount = 10
     where parent_id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101'$$,
  'P0001'::char(5), null::text, 'allocations of a submitted payment are frozen');

insert into payments.bank_account
  (id, tenant_id, name, bank_name, account, currency_code, owner_id,
   created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e201',
    '11111111-1111-1111-1111-111111111111', 'BANK-48', 'Main Bank',
    'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e202', 'USD',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into payments.bank_statement_line
  (id, tenant_id, name, bank_account, statement, line_date, description,
   amount, currency_code, status, payment_entry, matched_amount, fingerprint,
   owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e301',
    '11111111-1111-1111-1111-111111111111', 'BSL-48-MATCHED',
    'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e201',
    'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e401', '2026-02-15', 'Matched line',
    10, 'USD', 'Matched', 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101', 10, 'fp-48',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$update payments.bank_statement_line set description = 'Edited'
     where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e301'$$,
  'P0001'::char(5), '[user-facing] Matched bank statement lines are locked',
  'a matched statement line is locked');
select throws_ok(
  $$delete from payments.bank_statement_line
     where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e301'$$,
  'P0001'::char(5), '[user-facing] Matched bank statement lines are locked',
  'a matched statement line cannot be deleted');
select throws_ok(
  $$update payments.bank_statement_line
     set payment_entry = null, status = 'Unmatched', matched_amount = 0,
         description = 'Edited while un-matching'
     where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e301'$$,
  'P0001'::char(5), '[user-facing] Only the payment link can change while un-matching',
  'un-matching cannot edit another field');
select lives_ok(
  $$update payments.bank_statement_line
     set payment_entry = null, status = 'Unmatched', matched_amount = 0
     where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e301'$$,
  'un-matching clears the locked line');

select ok(
  exists (select 1 from audit.change_log
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and entity = 'payments.payment_entry'),
  'payment writes are audited');

reset role;
grant usage on schema extensions to erp_auth; -- pgTAP functions; rolled back with the test
set local role erp_auth;
select throws_ok(
  $$insert into payments.payment_entry
     (tenant_id, name, payment_type, party, posting_date, payment_account, amount)
     values ('11111111-1111-1111-1111-111111111111', 'PAY-48-CLIENT', 'Receive',
       'ACME', '2026-02-15', 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e202', 10)$$,
  '42501'::char(5), null::text, 'a role without business grants (erp_auth) cannot write payment tables');

select * from finish();
rollback;
