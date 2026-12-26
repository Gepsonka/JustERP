-- pgTAP: Payments module tables and guards (issue #61, ARCHITECTURE.md §6.4, §20, §22).
--
-- Payment Entry, its allocation child, the settings singleton and the
-- bank statement tables: no RLS, client roles hold no
-- grants, and the kernel's child lifecycle rule (a write hook since #358)
-- freezes allocations of a submitted payment. The allocation guard (over-allocation, foreign,
-- cancelled and other-currency invoices) and the matched statement line
-- lock are the module's write hooks since issue #359, tested in Python
-- (`modules/payments/tests/test_payments_write_guards.py`); this file
-- asserts no module trigger carries them. Real tables are used and the
-- file ends with a rollback, so nothing persists.
begin;
select plan(25);

select has_schema('payments', 'payments schema exists');
select has_table('payments', 'payment_entry', 'payment entry table exists');
select has_table('payments', 'payment_allocation', 'payment allocation table exists');
select has_table('payments', 'payment_settings', 'payment settings table exists');
select has_table('payments', 'bank_account', 'bank account table exists');
select has_table('payments', 'bank_statement', 'bank statement table exists');
select has_table('payments', 'bank_statement_line', 'bank statement line table exists');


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

select hasnt_trigger('payments', 'payment_entry', 'lifecycle_immutable',
  'no lifecycle trigger on payment entries: a kernel write hook (#358)');
select hasnt_trigger('payments', 'payment_allocation', 'child_lifecycle_immutable',
  'no child lifecycle trigger on allocations: a kernel write hook (#358)');
select ok(
  not exists (
    select 1 from pg_trigger
    where tgname in ('check_payment_allocation', 'lock_matched_statement_line')
  ),
  'no payments guard triggers: the rules are module write hooks');
select ok(
  not exists (
    select 1 from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'payments'
  ),
  'no payments functions');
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

-- What the payment and the statement line link to.
insert into accounting.account
  (id, tenant_id, name, account_code, account_name, root_type)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e202',
    '11111111-1111-1111-1111-111111111111', 'ACC-48', 'T48', 'Bank', 'Asset');
insert into payments.payment_entry
  (id, tenant_id, name, payment_type, party, posting_date, payment_account,
   amount, currency_code, owner_id, created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101',
    '11111111-1111-1111-1111-111111111111', 'PAY-48-OPEN', 'Receive', 'ACME',
    '2026-02-15', 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e202', 100, 'USD',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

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

update payments.payment_entry set docstatus = 1
 where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101';

insert into payments.bank_account
  (id, tenant_id, name, bank_name, account, currency_code, owner_id,
   created_by, modified_by)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e201',
    '11111111-1111-1111-1111-111111111111', 'BANK-48', 'Main Bank',
    'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e202', 'USD',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
insert into payments.bank_statement
  (id, tenant_id, name, bank_account, statement_date, imported_at)
  values ('e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e401',
    '11111111-1111-1111-1111-111111111111', 'BST-48',
    'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e201', '2026-02-28', now());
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
select lives_ok(
  $$update payments.bank_statement_line
     set payment_entry = null, status = 'Unmatched', matched_amount = 0
     where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e301'$$,
  'un-matching clears the locked line');

-- A payment rate is a positive number, not NaN or Infinity.
select throws_ok(
  $$update payments.payment_entry set exchange_rate = 'NaN'
     where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101'$$,
  '23514'::char(5), null::text, 'a NaN payment rate is refused');
select throws_ok(
  $$update payments.payment_entry set exchange_rate = 'Infinity'
     where id = 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e101'$$,
  '23514'::char(5), null::text, 'an infinite payment rate is refused');

create role erp_pgtap_t48 nologin; -- rolled back with the test
grant usage on schema extensions to erp_pgtap_t48; -- pgTAP functions
set local role erp_pgtap_t48;
select throws_ok(
  $$insert into payments.payment_entry
     (tenant_id, name, payment_type, party, posting_date, payment_account, amount)
     values ('11111111-1111-1111-1111-111111111111', 'PAY-48-CLIENT', 'Receive',
       'ACME', '2026-02-15', 'e0e0e0e0-e0e0-e0e0-e0e0-e0e0e0e0e202', 10)$$,
  '42501'::char(5), null::text, 'a role without business grants cannot write payment tables');

select * from finish();
rollback;
