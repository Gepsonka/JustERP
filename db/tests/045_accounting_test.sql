-- pgTAP: Accounting module tables (issue #59, ARCHITECTURE.md §6.4, §20, §22).
--
-- Account (the first real tree entity), Journal Entry (+ child lines),
-- Fiscal Year and Fiscal Period, and the append-only general ledger:
-- RLS is enabled and forced, tenant isolation holds through the engine
-- role, client roles hold no grants on business tables, and the
-- business rules hold at the database level — whatever code writes the
-- rows. The ledger entry table carries the `ledger_immutable` trigger
-- (no UPDATE or DELETE for any role) and no lifecycle trigger; the
-- deferred `gl_voucher_balanced` constraint trigger makes unbalanced
-- postings (including partially posted vouchers) impossible at commit;
-- group accounts hold no postings; postings into closed periods are
-- refused; fiscal years never overlap per tenant. The AccountBalance
-- cache table carries the dimension unique index the posting upsert
-- needs. Real accounting tables are asserted (like 033 does for
-- inventory): the guards live on them, and the file ends with a
-- rollback, so nothing persists.
begin;
select plan(79);

create schema t45;

select has_schema('accounting', 'accounting schema exists');
select has_table('accounting', 'account', 'account table exists');
select has_table('accounting', 'journal_entry', 'journal entry table exists');
select has_table('accounting', 'journal_entry_line', 'journal entry line table exists');
select has_table('accounting', 'fiscal_year', 'fiscal year table exists');
select has_table('accounting', 'fiscal_period', 'fiscal period table exists');
select has_table('accounting', 'gl_entry', 'gl entry table exists');
select has_table('accounting', 'gl_entry_balance', 'account balance cache table exists');

select ok(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'accounting' and c.relname in
      ('account', 'journal_entry', 'journal_entry_line',
       'fiscal_year', 'fiscal_period',
       'gl_entry', 'gl_entry_balance')
      and c.relrowsecurity and c.relforcerowsecurity) = 7,
  'RLS is enabled and forced on every accounting table');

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
-- columns, the voucher-balance constraint trigger, and the balance
-- dimension unique index.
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
select ok(
  exists (
    select 1 from pg_trigger
    where tgname = 'gl_voucher_balanced'
      and tgrelid = 'accounting.gl_entry'::regclass
      and tgdeferrable and tginitdeferred
  ),
  'ledger table carries the deferred gl_voucher_balanced constraint trigger');
select has_index('accounting', 'gl_entry_balance', 'uq_gl_entry_balance_dims',
  'balance cache dimension uniqueness index exists');

-- Posting guards and the fiscal-year overlap guard exist, out of client hands.
select has_function('accounting', 'enforce_gl_posting_guards', '{}',
  'gl posting guard function exists');
select has_function('accounting', 'enforce_gl_voucher_balanced', '{}',
  'voucher balance function exists');
select has_function('accounting', 'enforce_fiscal_year_no_overlap', '{}',
  'fiscal year overlap guard function exists');
select ok(
  not has_function_privilege('public', 'accounting.enforce_gl_voucher_balanced()', 'execute'),
  'public cannot execute the voucher balance guard');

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
select throws_ok(
  $$insert into accounting.fiscal_year
     (tenant_id, name, year_name, start_date, end_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'FY-T45-CLASH', 'FY-T45-CLASH',
       '2026-06-01', '2027-05-31',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'overlapping fiscal year refused at the database level');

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

-- RLS as the engine role, like the API and posting-service path.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);
select set_config('app.user_id', '11111111-1111-1111-1111-111111111111', true);

-- Posting guards: groups and closed periods refuse at the database level.
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-G',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0a0', '2026-02-10', 10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b0',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'posting to a group account refused');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-SHUT',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-01-10', 10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b1',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'posting into a closed period refused');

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

-- A balanced voucher commits: both legs land, the deferred trigger
-- fires clean at IMMEDIATE, and the sums agree.
savepoint t45_balanced;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-OK1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0c0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T45-OK2',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2', '2026-02-10', 0, 100,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0c0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select lives_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced IMMEDIATE$$,
  'balanced voucher passes the deferred trigger');
select lives_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced DEFERRED$$,
  'trigger mode reset for the next scenario');
rollback to savepoint t45_balanced;

-- A partially posted voucher (one leg only) can never commit.
savepoint t45_partial;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-HALF',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0d0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced IMMEDIATE$$,
  'P0001'::char(5), null::text, 'partially posted voucher refused at commit');
select lives_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced DEFERRED$$,
  'trigger mode reset for the next scenario');
rollback to savepoint t45_partial;

-- A fully posted but unbalanced voucher can never commit either.
savepoint t45_unbalanced;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-U1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0e0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T45-U2',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2', '2026-02-10', 0, 90,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0e0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced IMMEDIATE$$,
  'P0001'::char(5), null::text, 'unbalanced voucher refused at commit');
select lives_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced DEFERRED$$,
  'trigger mode reset for the tenant check');
rollback to savepoint t45_unbalanced;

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

-- Reversal linkage: reversals without an original, and with a forged
-- one, are refused; reversals into closed periods are refused too.
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      is_reversal, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-FAKE-REV',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', -10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b106', true,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'reversal without an original refused by the guard');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      is_reversal, reversal_of, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-FORGED-REV',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', -10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b107', true,
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'reversal with a forged original refused');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      is_reversal, reversal_of, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-SHUT-REV',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-01-10', -10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b108', true,
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'reversal into a closed period refused');

-- Multi-currency cross-checks: mismatched conversion and account
-- currency are refused at the database level.
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      transaction_currency, transaction_amount, exchange_rate,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-FX',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b109',
       'EUR', 1000, 0.9,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'mis-converted transaction leg refused');

-- Account shape guards: posted accounts keep their shape, parents are
-- groups, closed periods and years with periods cannot be dropped.
select throws_ok(
  $$delete from accounting.account
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0a0'$$,
  'P0001'::char(5), null::text, 'group with children cannot be deleted');
select throws_ok(
  $$delete from accounting.fiscal_period
     where id = 'c10c10c1-0c10-0c10-0c10-0c100c100c20'$$,
  'P0001'::char(5), null::text, 'closed period cannot be deleted');
select throws_ok(
  $$update accounting.fiscal_period set end_date = '2026-01-30'
     where id = 'c10c10c1-0c10-0c10-0c10-0c100c100c20'$$,
  'P0001'::char(5), null::text, 'closed period cannot change dates');
select throws_ok(
  $$delete from accounting.fiscal_year
     where id = 'f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0'$$,
  'P0001'::char(5), null::text, 'fiscal year with periods cannot be deleted');
savepoint t45_frozen_year;
update accounting.fiscal_year set is_closed = true
  where id = 'f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0';
select throws_ok(
  $$update accounting.fiscal_year set end_date = '2026-11-30'
     where id = 'f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0'$$,
  'P0001'::char(5), null::text, 'closed fiscal year cannot change dates');
rollback to savepoint t45_frozen_year;
select throws_ok(
  $$insert into accounting.fiscal_year
     (tenant_id, name, year_name, start_date, end_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'FY-T45-BAD', 'FY-T45-BAD',
       '2026-12-31', '2026-01-01',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'fiscal year ending before it starts refused');
select throws_ok(
  $$insert into accounting.fiscal_year
     (tenant_id, name, year_name, start_date, end_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'FY-T45-LONG', 'FY-T45-LONG',
       '2026-01-01', '2126-01-01',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'fiscal year over 18 months refused');

-- The closing exemption is narrow: a closing journal posting on any
-- other date than its year's end is refused like any other voucher.
insert into accounting.journal_entry
  (id, tenant_id, name, posting_date, fiscal_year, is_closing_entry,
   owner_id, created_by, modified_by)
  values ('b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b200',
    '11111111-1111-1111-1111-111111111111', 'JV-T45-CLOSE', '2026-12-31',
    'f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0', true,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-CLOSE-OFF',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-01-10', 10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b200',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'closing journal off its year-end date refused');
savepoint t45_closing;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-CLOSE-OK1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-12-31', 10, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b200',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T45-CLOSE-OK2',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2', '2026-12-31', 0, 10,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b200',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select lives_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced IMMEDIATE$$,
  'closing journal on its year-end date passes');
select lives_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced DEFERRED$$,
  'trigger mode reset');
rollback to savepoint t45_closing;

-- A posted account cannot be deleted or reshaped, whatever the role.
-- (Posted here: the balanced FROZEN voucher debited T45-C above.)
select throws_ok(
  $$delete from accounting.account
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1'$$,
  'P0001'::char(5), null::text, 'posted account cannot be deleted');
select throws_ok(
  $$update accounting.account set is_group = true
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1'$$,
  'P0001'::char(5), null::text, 'posted account cannot turn into a group');
select throws_ok(
  $$update accounting.account set root_type = 'Expense'
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1'$$,
  'P0001'::char(5), null::text, 'posted account cannot change root type');
select throws_ok(
  $$update accounting.account set parent_account = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1'
     where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2'$$,
  'P0001'::char(5), null::text, 'account cannot parent under a leaf');

-- A valid reversal of a February voucher AFTER February is closed must
-- be refused at the DB level (not a forged `reversal_of`: the linkage
-- check would fire first and mask the period check).
savepoint t45_rev_closed;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-RC1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T45-RC2',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2', '2026-02-10', 0, 100,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
update accounting.fiscal_period set is_closed = true
  where id = 'c10c10c1-0c10-0c10-0c10-0c100c100c10';
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      is_reversal, reversal_of, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-RC-REV',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', -100, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a0', true,
       (select id from accounting.gl_entry where name = 'GLE-T45-RC1'),
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'valid reversal into a closed period refused');
rollback to savepoint t45_rev_closed;

-- A reversal whose amount differs from its original is refused.
savepoint t45_rev_amount;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-RA1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a1',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      is_reversal, reversal_of, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-RA-REV',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', -5, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a1', true,
       (select id from accounting.gl_entry where name = 'GLE-T45-RA1'),
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'reversal with a different amount refused');
rollback to savepoint t45_rev_amount;

-- A reversal pointing at another voucher's row is refused.
savepoint t45_rev_voucher;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-RV1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a2',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      is_reversal, reversal_of, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-RV-REV',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', -100, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a3', true,
       (select id from accounting.gl_entry where name = 'GLE-T45-RV1'),
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'reversal pointing at another voucher refused');
rollback to savepoint t45_rev_voucher;

-- A closed fiscal year with no periods refuses postings.
savepoint t45_closed_year;
insert into accounting.fiscal_year
  (id, tenant_id, name, year_name, start_date, end_date, is_closed,
   owner_id, created_by, modified_by)
  values ('f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f1',
    '11111111-1111-1111-1111-111111111111', 'FY-T45-SHUT', 'FY-T45-SHUT',
    '2030-01-01', '2030-12-31', true,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-CY',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2030-05-10', 10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a4',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'posting into a closed fiscal year refused');
rollback to savepoint t45_closed_year;

-- A sub-cent imbalance cannot commit (whole-unit deltas would mask a
-- 2-decimal rounding of the balance check).
savepoint t45_subcent;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-SC1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100.0000, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a5',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T45-SC2',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2', '2026-02-10', 0, 99.9999,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a5',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced IMMEDIATE$$,
  'P0001'::char(5), null::text, '0.0001 imbalance refused at commit');
select lives_ok(
  $$SET CONSTRAINTS accounting.gl_voucher_balanced DEFERRED$$,
  'trigger mode reset');
rollback to savepoint t45_subcent;

-- An account-currency mismatch is refused at the database level (the
-- conversion itself is consistent here: only the account is wrong).
savepoint t45_fx_acct;
update accounting.account set currency = 'USD'
  where id = 'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1';
select throws_ok(
  $$insert into accounting.gl_entry
     (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
      transaction_currency, transaction_amount, exchange_rate,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T45-FX',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 900, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b1a6',
       'EUR', 1000, 0.9,
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'EUR leg on a USD account refused');
rollback to savepoint t45_fx_acct;

-- Tenant isolation: the other tenant sees none of this tenant's rows,
-- on every accounting table, and cannot write rows for this tenant.
select set_config('app.tenant_id', '22222222-2222-2222-2222-222222222222', true);
select is(
  (select count(*) from accounting.gl_entry)::int, 0,
  'cross-tenant ledger reads stay empty');
select is(
  (select count(*) from accounting.account)::int, 0,
  'cross-tenant account reads stay empty');
select is(
  (select count(*) from accounting.journal_entry)::int, 0,
  'cross-tenant journal reads stay empty');
select is(
  (select count(*) from accounting.journal_entry_line)::int, 0,
  'cross-tenant journal line reads stay empty');
select is(
  (select count(*) from accounting.fiscal_year)::int, 0,
  'cross-tenant fiscal year reads stay empty');
select is(
  (select count(*) from accounting.fiscal_period)::int, 0,
  'cross-tenant fiscal period reads stay empty');
select is(
  (select count(*) from accounting.gl_entry_balance)::int, 0,
  'cross-tenant balance reads stay empty');
select throws_ok(
  $$insert into accounting.fiscal_year
     (tenant_id, name, year_name, start_date, end_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'FY-XT', 'FY-XT',
       '2031-01-01', '2031-12-31',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '42501'::char(5), null::text, 'other tenant cannot write rows for this tenant');
reset role;

select * from finish();
rollback;
