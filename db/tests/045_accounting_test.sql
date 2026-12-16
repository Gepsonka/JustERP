-- pgTAP: Accounting module tables (issue #59, ARCHITECTURE.md §6.4, §20, §22).
--
-- Account (the first real tree entity), Journal Entry (+ child lines),
-- Fiscal Year and Fiscal Period, and the append-only general ledger:
-- no RLS, tenant isolation holds through the engine, client roles hold no
-- grants on business tables, and the storage rules (CHECK constraints,
-- the kernel's tree and ledger triggers) hold whatever code writes the
-- rows. The ledger entry table carries the `ledger_immutable` trigger (no
-- UPDATE or DELETE for any role) and no lifecycle trigger. The business
-- rules (balanced vouchers, posting guards, account, period and
-- fiscal-year guards) are the module's write hooks since issue #359 and
-- are tested in Python (`modules/accounting/tests/test_accounting_write_guards.py`):
-- this file asserts that no module trigger or function carries them. The
-- AccountBalance cache table carries the dimension unique index the
-- posting upsert needs. Real accounting tables are asserted (like 033
-- does for inventory), and the file ends with a rollback, so nothing
-- persists.
begin;
select plan(34);

create schema t45;

select has_schema('accounting', 'accounting schema exists');
select has_table('accounting', 'account', 'account table exists');
select has_table('accounting', 'journal_entry', 'journal entry table exists');
select has_table('accounting', 'journal_entry_line', 'journal entry line table exists');
select has_table('accounting', 'fiscal_year', 'fiscal year table exists');
select has_table('accounting', 'fiscal_period', 'fiscal period table exists');
select has_table('accounting', 'gl_entry', 'gl entry table exists');
select has_table('accounting', 'gl_entry_balance', 'account balance cache table exists');


select ok(not has_table_privilege('public', 'accounting.account',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on accounting.account');
select ok(not has_table_privilege('public', 'accounting.gl_entry',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on the ledger table');
select ok(not has_table_privilege('public', 'accounting.gl_entry_balance',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on the balance cache table');
select ok(not has_table_privilege('public', 'accounting.fiscal_year',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on fiscal years');

-- Business-key uniqueness (soft-deleted rows stay out).
select has_index('accounting', 'account', 'uq_account_tenant_id_code',
  'account code uniqueness index exists');
select has_index('accounting', 'fiscal_year', 'uq_fiscal_year_tenant_id_name',
  'fiscal year name uniqueness index exists');
select has_index('accounting', 'fiscal_period', 'uq_fiscal_period_year_name',
  'fiscal period per-year uniqueness index exists');

-- Ledger wiring: the immutable guard, no lifecycle, posting-link
-- columns and the balance dimension unique index.
select has_trigger('accounting', 'gl_entry', 'ledger_immutable',
  'ledger table carries the ledger_immutable trigger');
select ok(
  not exists (
    select 1 from pg_trigger
    where tgname = 'lifecycle_immutable'
      and tgrelid = 'accounting.gl_entry'::regclass
  ),
  'ledger table carries no lifecycle trigger');
select has_column('accounting', 'gl_entry', 'source_entity',
  'ledger table has source_entity');
select has_column('accounting', 'gl_entry', 'is_reversal',
  'ledger table has is_reversal');
select has_index('accounting', 'gl_entry_balance', 'uq_gl_entry_balance_dims',
  'balance cache dimension uniqueness index exists');

-- Postgres is plain storage (epic #364): the business rules are module
-- write hooks, so the module adds no trigger of its own and no trigger
-- function (only the CHECK helper `is_finite_amount` remains).
select ok(
  not exists (
    select 1 from pg_trigger t
    join pg_class c on c.oid = t.tgrelid
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'accounting'
      and t.tgname in (
        'fiscal_year_no_overlap', 'gl_posting_guards', 'gl_voucher_balanced',
        'account_guards_insert', 'account_guards_update', 'account_guards_delete',
        'period_guards_update', 'period_guards_delete', 'fiscal_year_delete_guard',
        'fiscal_year_frozen_dates', 'period_dates')
  ),
  'no accounting guard triggers: the rules are module write hooks');
select ok(
  not exists (
    select 1 from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'accounting' and p.prorettype = 'trigger'::regtype
  ),
  'no accounting trigger functions');

-- Seed masters: a group with two leaves, an income account, one fiscal
-- year and one open plus one closed period.
insert into accounting.account
  (id, tenant_id, name, account_code, account_name, root_type, is_group,
   owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0a0',
    '11111111-1111-1111-1111-111111111111', 'ACC-T45-G', 'T45-G', 'Group', 'Asset', true,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1',
    '11111111-1111-1111-1111-111111111111', 'ACC-T45-C', 'T45-C', 'Cash', 'Asset', false,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2',
    '11111111-1111-1111-1111-111111111111', 'ACC-T45-I', 'T45-I', 'Income', 'Income', false,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select lives_ok(
  $$update accounting.account set parent_account = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0a0'
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1'$$,
  'leaf parented under the group');
select throws_ok(
  $$update accounting.account set parent_account = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1'
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0a0'$$,
  'P0001'::char(5), null::text, 'tree cycle refused at the database level');

insert into accounting.fiscal_year
  (id, tenant_id, name, year_name, start_date, end_date,
   owner_id, created_by, modified_by)
  values ('f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0',
    '11111111-1111-1111-1111-111111111111', 'FY-T45', 'FY-T45',
    '2026-01-01', '2026-12-31',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

insert into accounting.fiscal_period
  (id, tenant_id, name, fiscal_year, period_name, start_date, end_date, is_closed,
   owner_id, created_by, modified_by)
  values ('c10c10c1-0c10-0c10-0c10-0c100c100c10',
    '11111111-1111-1111-1111-111111111111', 'P-T45-OPEN',
    'f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0', '2026-02', '2026-02-01', '2026-02-28', false,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('c10c10c1-0c10-0c10-0c10-0c100c100c20',
    '11111111-1111-1111-1111-111111111111', 'P-T45-SHUT',
    'f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0', '2026-01', '2026-01-01', '2026-01-31', true,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');

-- As the engine role, like the API and posting-service path.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.user_id', '11111111-1111-1111-1111-111111111111', true);

-- Leg shape: originals are positive and one-sided; reversals negative
-- and one-sided; anything else fails the check.
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-BOTH',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 10, 10,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b2',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'two-sided original leg refused by the check');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-NEG',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', -10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b3',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'negative original leg refused by the check');

-- Immutability: updates and deletes fail for the engine role too.
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-FROZEN',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0f0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T45-FROZEN2',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2', '2026-02-10', 0, 100,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0f0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$update accounting.gl_entry set debit = 5 where name = 'GLE-T45-FROZEN'$$,
  'P0001'::char(5), null::text, 'engine role cannot update ledger rows');
select throws_ok(
  $$delete from accounting.gl_entry where name = 'GLE-T45-FROZEN'$$,
  'P0001'::char(5), null::text, 'engine role cannot delete ledger rows');

-- Finiteness: NaN and infinities are refused on every money column of
-- both the ledger and the draft lines (they defeat every comparison).
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-NAN',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 'NaN', 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b101',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'NaN debit refused by the finiteness check');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-INF',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 'Infinity', 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b102',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'Infinity debit refused by the finiteness check');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      transaction_amount, exchange_rate,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-NINF',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b103',
       '-Infinity', 1,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, '-Infinity transaction amount refused');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-HUGE',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10',
       100000000000000000000, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b104',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'out-of-range debit refused by the bounds check');
insert into accounting.journal_entry
  (id, tenant_id, name, posting_date, owner_id, created_by, modified_by)
  values ('b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b105',
    '11111111-1111-1111-1111-111111111111', 'JV-T45-DRAFT', '2026-02-10',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$insert into accounting.journal_entry_line
     (tenant_id, parent_id, parent_field, idx, account, debit, credit)
     values ('11111111-1111-1111-1111-111111111111',
       'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b105', 'lines', 0,
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', 'NaN', 0)$$,
  '23514'::char(5), null::text, 'NaN draft leg refused by the finiteness check');

-- A fiscal year ending before it starts fails its range CHECK.
select throws_ok(
  $$insert into accounting.fiscal_year
     (tenant_id, name, year_name, start_date, end_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'FY-T45-BAD', 'FY-T45-BAD',
       '2026-12-31', '2026-01-01',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'fiscal year ending before it starts refused by the range check');

reset role;

select * from finish();
rollback;
