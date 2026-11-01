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
select plan(43);

create schema t42;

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

select table_privs_are('accounting', 'account', 'anon', array[]::text[],
  'anon has no privileges on accounting.account');
select table_privs_are('accounting', 'gl_entry', 'authenticated', array[]::text[],
  'authenticated has no privileges on the ledger table');
select table_privs_are('accounting', 'gl_entry_balance', 'authenticated', array[]::text[],
  'authenticated has no privileges on the balance cache table');
select table_privs_are('accounting', 'fiscal_year', 'anon', array[]::text[],
  'anon has no privileges on fiscal years');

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
  not has_function_privilege('anon', 'accounting.enforce_gl_voucher_balanced()', 'execute'),
  'anon cannot execute the voucher balance guard');

-- Seed masters: a group with two leaves, an income account, one fiscal
-- year and one open plus one closed period.
insert into accounting.account
  (id, tenant_id, name, account_code, account_name, root_type, is_group,
   owner_id, created_by, modified_by)
  values ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0a0',
    '11111111-1111-1111-1111-111111111111', 'ACC-T42-G', 'T42-G', 'Group', 'Asset', true,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1',
    '11111111-1111-1111-1111-111111111111', 'ACC-T42-C', 'T42-C', 'Cash', 'Asset', false,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2',
    '11111111-1111-1111-1111-111111111111', 'ACC-T42-I', 'T42-I', 'Income', 'Income', false,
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
    '11111111-1111-1111-1111-111111111111', 'FY-T42', 'FY-T42',
    '2026-01-01', '2026-12-31',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$insert into accounting.fiscal_year
     (tenant_id, name, year_name, start_date, end_date,
      owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'FY-T42-CLASH', 'FY-T42-CLASH',
       '2026-06-01', '2027-05-31',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  'P0001'::char(5), null::text, 'overlapping fiscal year refused at the database level');

insert into accounting.fiscal_period
  (id, tenant_id, name, fiscal_year, period_name, start_date, end_date, is_closed,
   owner_id, created_by, modified_by)
  values ('c10c10c1-0c10-0c10-0c10-0c100c100c10',
    '11111111-1111-1111-1111-111111111111', 'P-T42-OPEN',
    'f0f0f0f0-f0f0-f0f0-f0f0-f0f0f0f0f0f0', '2026-02', '2026-02-01', '2026-02-28', false,
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('c10c10c1-0c10-0c10-0c10-0c100c100c20',
    '11111111-1111-1111-1111-111111111111', 'P-T42-SHUT',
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
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-G',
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
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-SHUT',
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
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-BOTH',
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
     values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-NEG',
       'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', -10, 0,
       'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0b3',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111',
       '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'negative original leg refused by the check');

-- A balanced voucher commits: both legs land, the deferred trigger
-- fires clean at IMMEDIATE, and the sums agree.
savepoint t42_balanced;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-OK1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0c0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T42-OK2',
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
rollback to savepoint t42_balanced;

-- A partially posted voucher (one leg only) can never commit.
savepoint t42_partial;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-HALF',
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
rollback to savepoint t42_partial;

-- A fully posted but unbalanced voucher can never commit either.
savepoint t42_unbalanced;
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-U1',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0e0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T42-U2',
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
rollback to savepoint t42_unbalanced;

-- Immutability: updates and deletes fail for the engine role too.
insert into accounting.gl_entry
  (tenant_id, name, account, posting_date, debit, credit, source_entity, source_id,
   owner_id, created_by, modified_by)
  values ('11111111-1111-1111-1111-111111111111', 'GLE-T42-FROZEN',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b1', '2026-02-10', 100, 0,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0f0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111'),
  ('11111111-1111-1111-1111-111111111111', 'GLE-T42-FROZEN2',
    'a0a0a0a0-a0a0-a0a0-a0a0-a0a0a0a0a0b2', '2026-02-10', 0, 100,
    'accounting.JournalEntry', 'b0b0b0b0-b0b0-b0b0-b0b0-b0b0b0b0b0f0',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$update accounting.gl_entry set debit = 5 where name = 'GLE-T42-FROZEN'$$,
  'P0001'::char(5), null::text, 'engine role cannot update ledger rows');
select throws_ok(
  $$delete from accounting.gl_entry where name = 'GLE-T42-FROZEN'$$,
  'P0001'::char(5), null::text, 'engine role cannot delete ledger rows');

-- Tenant isolation: the other tenant sees none of this tenant's rows.
select set_config('app.tenant_id', '22222222-2222-2222-2222-222222222222', true);
select is(
  (select count(*) from accounting.gl_entry)::int, 0,
  'cross-tenant ledger reads stay empty');
select is(
  (select count(*) from accounting.account)::int, 0,
  'cross-tenant account reads stay empty');
reset role;

select * from finish();
rollback;
